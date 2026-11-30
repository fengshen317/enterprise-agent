"""在当前管理员会话内完成 QQ 机器人的扫码授权。"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from pydantic import BaseModel
from qqbot_agent_sdk.onboard import OnboardExpiredError, start_onboard

from app.channels.enterprise import ChannelAppInput, ChannelAppView, EnterpriseChannelService
from app.core.errors import ApplicationError
from app.schemas.auth import ResourceScope

QR_TTL_SECONDS = 300
QR_START_TIMEOUT_SECONDS = 20
QrStatus = Literal["waiting", "authorized", "expired", "failed"]


class QQOnboardingView(BaseModel):
    """管理员可见的授权进度，机器人密钥留在服务端。"""

    id: UUID
    status: QrStatus
    qr_url: str = ""
    app_id: str = ""


@dataclass
class _PendingAuthorization:
    """在扫码与网页确认之间暂存同一会话的授权结果。"""

    id: UUID
    owner_session_id: UUID
    baseline: ChannelAppView
    ready: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    status: QrStatus = "waiting"
    qr_url: str = field(default="", repr=False)
    app_id: str = ""
    secret: str = field(default="", repr=False)
    task: asyncio.Task[None] | None = field(default=None, repr=False)
    expiry: asyncio.TimerHandle | None = field(default=None, repr=False)

    def view(self) -> QQOnboardingView:
        """返回页面需要的字段，扫码完成后收起二维码。"""
        return QQOnboardingView(
            id=self.id, status=self.status, app_id=self.app_id,
            qr_url=self.qr_url if self.status == "waiting" else "",
        )


class QQOnboarding:
    """通过腾讯 SDK 获取凭证，管理员确认后复用企业机器人保存逻辑。"""

    def __init__(self, channels: EnterpriseChannelService) -> None:
        """使用企业通道的配置与加密能力。"""
        self.channels = channels
        self._pending: _PendingAuthorization | None = None
        self._lock = asyncio.Lock()
        # SDK 会记录腾讯授权任务号和原始错误，授权页面只需通用的失败状态。
        logging.getLogger("qqbot_agent_sdk.onboard").setLevel(logging.CRITICAL)

    async def start(self, owner_session_id: UUID) -> QQOnboardingView:
        """开启一次扫码授权并等待官方二维码。"""
        async with self._lock:
            baseline = await self.channels.qq_app()
            if self._pending is not None:
                self._discard(self._pending)
            pending = _PendingAuthorization(uuid4(), owner_session_id, baseline)
            self._pending = pending
            pending.task = asyncio.create_task(self._authorize(pending))
            # 到期释放服务端暂存的密钥，即使用户已经关闭网页。
            pending.expiry = asyncio.get_running_loop().call_later(QR_TTL_SECONDS, self._discard, pending)
        try:
            await asyncio.wait_for(pending.ready.wait(), QR_START_TIMEOUT_SECONDS)
        except TimeoutError as exc:
            self._discard(pending)
            raise ApplicationError("QQ_QR_UNAVAILABLE", "获取 QQ 授权二维码超时，请重试", 502) from exc
        except asyncio.CancelledError:
            self._discard(pending)
            raise
        self._get(owner_session_id, pending.id)
        if pending.status == "failed":
            self._discard(pending)
            raise ApplicationError("QQ_QR_UNAVAILABLE", "暂时无法获取 QQ 授权二维码，请重试", 502)
        return pending.view()

    def status(self, owner_session_id: UUID, authorization_id: UUID) -> QQOnboardingView:
        """仅向发起扫码的管理员会话返回状态。"""
        return self._get(owner_session_id, authorization_id).view()

    async def finish(
        self, owner_session_id: UUID, authorization_id: UUID, scope: ResourceScope, sandbox: bool,
    ) -> ChannelAppView:
        """确认扫码配置，成功后消费会话，避免重复保存。"""
        async with self._lock:
            pending = self._get(owner_session_id, authorization_id)
            if pending.status != "authorized":
                raise ApplicationError("QQ_QR_NOT_AUTHORIZED", "请先在手机 QQ 里确认授权", 409)
            app = await self.channels.save_scanned_qq(
                scope,
                ChannelAppInput(
                    channel_type="qq", external_app_id=pending.app_id, secret=pending.secret, sandbox=sandbox,
                ),
                pending.baseline,
            )
            self._discard(pending)
            return app

    async def cancel(self, owner_session_id: UUID, authorization_id: UUID) -> None:
        """取消仍属于当前会话的授权。"""
        async with self._lock:
            self._discard(self._get(owner_session_id, authorization_id))

    async def close(self) -> None:
        """随 API 关闭官方轮询任务。"""
        pending = self._pending
        if pending is not None:
            self._discard(pending)
            if pending.task is not None:
                await asyncio.gather(pending.task, return_exceptions=True)

    async def _authorize(self, pending: _PendingAuthorization) -> None:
        """运行官方扫码流程，并将 SDK 异常转换为页面状态。"""

        def show_qr(url: str) -> None:
            """只向页面提供 QQ 官方授权链接。"""
            target = urlsplit(url)
            if target.scheme != "https" or target.netloc != "q.qq.com":
                pending.status = "failed"
            else:
                pending.qr_url = url
            pending.ready.set()

        try:
            result = await start_onboard(on_qr_ready=show_qr, poll_timeout=QR_TTL_SECONDS)
            if pending.status == "failed":
                return
            app_id, secret = result.app_id.strip(), result.client_secret.strip()
            if not 0 < len(app_id) <= 128 or not 0 < len(secret) <= 512:
                pending.status = "failed"
                return
            pending.app_id, pending.secret = app_id, secret
            pending.status = "authorized"
        except (OnboardExpiredError, TimeoutError):
            pending.status = "expired"
        except Exception:
            # 上游异常可能包含授权链接或响应体，不向浏览器和业务日志透传。
            pending.status = "failed"
        finally:
            pending.ready.set()

    def _get(self, owner_session_id: UUID, authorization_id: UUID) -> _PendingAuthorization:
        """校验授权尚未消费，且属于调用方当前的登录会话。"""
        pending = self._pending
        if pending is None or pending.id != authorization_id or pending.owner_session_id != owner_session_id:
            raise ApplicationError("QQ_QR_NOT_FOUND", "扫码授权已结束，请重新获取二维码", 404)
        return pending

    def _discard(self, pending: _PendingAuthorization) -> None:
        """使旧二维码失效并释放临时凭证。"""
        if self._pending is pending:
            self._pending = None
        if pending.expiry is not None:
            pending.expiry.cancel()
        if pending.task is not None and not pending.task.done():
            pending.task.cancel()
        pending.qr_url = pending.secret = ""
        pending.ready.set()
