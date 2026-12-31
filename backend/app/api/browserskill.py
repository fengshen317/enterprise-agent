"""将 BrowserSkill 一次性授权和序列用户、空间绑定，令牌仅由原版 daemon 验证。"""

import asyncio
import json
import re
from contextlib import suppress
from datetime import datetime
from typing import Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, Request, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException
from websockets.typing import Origin, Subprotocol

from app.api.auth import ScopeDependency
from app.api.browser import NO_STORE, service
from app.core.config import Settings
from app.core.errors import ApplicationError
from app.models.browser import BrowserRecord
from app.models.identity import User
from app.schemas.browser import BrowserPairingView
from app.schemas.browser_task import BrowserTaskView
from app.services.browser_read import PAIRING_TTL, BrowserReadService, _digest, _now, _owned
from app.services.browser_tasks import BrowserTaskService
from app.services.browserskill import ENDPOINT, command, unavailable
from app.services.browserskill_tasks import execute

router = APIRouter(prefix="/api/browser/bsk", tags=["BrowserSkill"])


@router.post("/tasks/{task_id}")
async def execute_task(
    task_id: UUID, request: Request, response: Response, scope: ScopeDependency, confirmed: bool = False,
    tab_choice: UUID | None = None,
) -> BrowserTaskView:
    """仅让已经登录的任务持有人执行卡片展示的固定步骤。"""
    return await execute(service(request, response), scope, task_id, confirmed, tab_choice.hex if tab_choice else None)


class Exchange(BaseModel):
    """只接收扩展约定的配对或续期消息。"""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    action: Literal["pair", "renew"]
    next_token: str = Field(pattern=r"^[\w-]{43}$", repr=False)
    label: str = Field(default="", max_length=200)


@router.get("")
async def status(request: Request, response: Response, scope: ScopeDependency) -> dict[str, bool]:
    """返回部署开关，设备归属从既有设备列表读取。"""
    browser = service(request, response)
    return {"enabled": browser.settings.browserskill_enabled and browser.availability().local_enabled}


@router.post("/pairing")
async def pairing(request: Request, response: Response, scope: ScopeDependency) -> BrowserPairingView:
    """只在创建时返回一次链接，数据库仅保留与发起人关联的摘要。"""
    browser = service(request, response)
    async with browser.factory.begin() as db:
        await BrowserTaskService._require_workspace(db, scope)
        user = await db.get(User, scope.user_id)
        if not user:
            raise unavailable()
        expires = _now() + PAIRING_TTL
        link = await command(browser.settings, "pair")
        _, _, secret = link.partition("#")
        if not re.fullmatch(r"[a-zA-Z0-9_-]{32,256}", secret):
            raise unavailable()
        db.add(BrowserRecord(
            workspace_id=scope.workspace_id, user_id=scope.user_id, kind="bsk_pair", expires_at=expires,
            lookup=_digest("bsk:" + secret), payload={"session_version": user.session_version},
        ))
        return BrowserPairingView(code=link, expires_at=expires)


@router.delete("/devices/{identifier}")
async def revoke(identifier: UUID, request: Request, response: Response, scope: ScopeDependency) -> dict[str, bool]:
    """撤销本人设备并让 daemon 断开该连接。"""
    browser = service(request, response)
    async with browser.factory.begin() as db:
        record = await db.scalar(_owned(scope, "bsk_device").where(BrowserRecord.id == identifier).with_for_update())
        if not record:
            raise ApplicationError("BSK_NOT_FOUND", "设备不存在或已失效", 404)
        await command(browser.settings, "revoke", record.payload["device_id"])
        await db.delete(record)
    return {"revoked": True}


async def exchange(settings: Settings, authorization: str, body: Exchange) -> dict[str, str]:
    """由官方实现核验、轮换凭据，代理禁用环境代理和重定向。"""
    target = f"http://127.0.0.1:{settings.browserskill_port}{ENDPOINT}/authorize"
    async with httpx.AsyncClient(trust_env=False) as client:
        result = await client.post(
            target, headers={"Authorization": authorization}, json=body.model_dump(exclude_unset=True),
        )
    if result.status_code != 200:
        raise ApplicationError("BSK_REJECTED", "设备授权未通过", result.status_code)
    data: dict[str, str] = result.json()
    return data


@router.post("/extension/authorize")
async def authorize(request: Request, response: Response) -> dict[str, str]:
    """配对使用一次性链接，续期按 daemon 返回的稳定设备标识查找，禁止覆盖其他账号。"""
    response.headers.update(NO_STORE)
    browser: BrowserReadService = request.app.state.browser_read_service
    settings = browser.settings
    authorization = request.headers.get("authorization", "")
    if not settings.browserskill_enabled or not settings.browser_pilot_enabled or not re.fullmatch(
        r"Bearer [a-zA-Z0-9_-]{32,256}", authorization
    ):
        raise ApplicationError("BSK_REJECTED", "设备授权未通过", 401)
    try:
        body = Exchange.model_validate_json(await request.body())
    except ValueError:
        raise ApplicationError("BSK_INVALID", "授权格式错误", 400) from None
    async with browser.factory.begin() as db:
        pair = None
        if body.action == "pair":
            pair = await db.scalar(select(BrowserRecord).where(
                BrowserRecord.kind == "bsk_pair", BrowserRecord.expires_at > _now(),
                BrowserRecord.lookup == _digest("bsk:" + authorization[7:]),
            ).with_for_update())
            if not pair:
                raise ApplicationError("BSK_REJECTED", "配对链接无效或已过期", 401)
        grant = await exchange(settings, authorization, body)
        device = grant["device_id"]
        expires = datetime.fromisoformat(grant["expires_at"])
        key = _digest("bsk-device:" + device)
        if pair:
            devices = json.loads(await command(settings, "devices", "--json"))
            remote = next((d for d in devices if d["device_id"] == device and d["kind"] == "remote"), None)
            if not remote:
                raise unavailable()
            pair.kind = "bsk_device"
            pair.lookup = key
            pair.expires_at = expires
            pair.payload = {
                **pair.payload, "name": "BrowserSkill · " + (body.label or "浏览器")[:70],
                "device_id": device, "browser_id": remote["browser_id"],
            }
        else:
            existing = await db.scalar(select(BrowserRecord).where(
                BrowserRecord.kind == "bsk_device", BrowserRecord.lookup == key,
            ).with_for_update())
            if not existing:
                raise ApplicationError("BSK_REJECTED", "请重新配对", 401)
            existing.expires_at = expires
    return grant


@router.websocket("/extension")
async def extension(socket: WebSocket) -> None:
    """仅向固定回环服务转发扩展帧，握手成功前不接受公网连接。"""
    settings: Settings = socket.app.state.settings
    protocols = socket.scope["subprotocols"]
    if not (settings.browserskill_enabled and settings.browser_pilot_enabled and len(protocols) == 1
            and re.fullmatch(r"bsk-auth\.[A-Za-z0-9_-]{43}", protocols[0])):
        await socket.close()
        return
    protocol = Subprotocol(protocols[0])
    target = f"ws://127.0.0.1:{settings.browserskill_port}{ENDPOINT}"
    try:
        async with connect(
            target, subprotocols=[protocol], origin=Origin(socket.headers.get("origin", "")),
            proxy=None, max_size=16 * 1024 * 1024,
        ) as peer:
            if peer.subprotocol != protocol:
                return
            await socket.accept(subprotocol=protocol)

            async def forward() -> None:
                """浏览器发来的应答和事件保持原始顺序。"""
                while True:
                    await peer.send(await socket.receive_text())

            async def backward() -> None:
                """不解释或记录包含页面数据的内部协议帧。"""
                async for frame in peer:
                    if isinstance(frame, bytes):
                        await socket.send_bytes(frame)
                    else:
                        await socket.send_text(frame)

            jobs = [asyncio.create_task(forward()), asyncio.create_task(backward())]
            try:
                await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for job in jobs:
                    job.cancel()
                await asyncio.gather(*jobs, return_exceptions=True)
    except (WebSocketException, OSError, WebSocketDisconnect):
        pass
    finally:
        with suppress(WebSocketDisconnect):
            await socket.close()
