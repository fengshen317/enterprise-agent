"""按已授权用户、工作空间和会话隔离浏览器读取。"""

import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from cryptography.fernet import Fernet, InvalidToken
from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql import Select

from app.core.config import Settings
from app.core.errors import ApplicationError
from app.models.browser import BrowserRecord
from app.models.identity import User, Workspace, WorkspaceMembership
from app.schemas.auth import ResourceScope
from app.schemas.browser import (
    BrowserAvailability,
    BrowserClaim,
    BrowserCloudStart,
    BrowserCloudView,
    BrowserDeviceReceipt,
    BrowserInput,
    BrowserPairingView,
    BrowserResult,
    BrowserSnapshot,
    BrowserText,
    page_origin,
    page_url,
)
from app.schemas.browser_task import (
    BrowserField,
    BrowserFormPreview,
    BrowserPageAction,
    BrowserPageOverview,
    BrowserWorkflowState,
)

PAIRING_TTL = timedelta(minutes=5)
DEVICE_TTL = timedelta(days=7)
READ_TTL = timedelta(hours=24)
CLOUD_TTL = timedelta(minutes=15)
LOGIN_TTL = timedelta(hours=24)
MAX_LOCAL_RESULTS = 10
MAX_WORKER_RESPONSE = 2_000_000


def _now() -> datetime:
    """统一以 UTC 计算试点各项有效期。"""
    return datetime.now(UTC)


def _digest(value: str) -> str:
    """数据库索引只需要高熵令牌摘要。"""
    return sha256(value.encode()).hexdigest()


def _owned(scope: ResourceScope, kind: str) -> Select[tuple[BrowserRecord]]:
    """借助服务端身份选择当前用户仍有效的记录。"""
    return select(BrowserRecord).where(
        BrowserRecord.workspace_id == scope.workspace_id, BrowserRecord.user_id == scope.user_id,
        BrowserRecord.kind == kind, BrowserRecord.expires_at > _now(),
    )


def _record_result(row: BrowserRecord) -> BrowserResult:
    """将已验证结果转为接口所需的字段。"""
    return BrowserResult.model_validate({**row.payload, "id": row.id, "created_at": row.created_at})


async def browser_result(
    factory: async_sessionmaker[AsyncSession], scope: ResourceScope, result_id: UUID
) -> BrowserResult:
    """只凭用户主动引用的编号返回同账号同空间内的结果。"""
    async with factory() as db:
        record = await db.scalar(_owned(scope, "result").where(BrowserRecord.id == result_id))
        if record is None:
            raise ApplicationError("BROWSER_NOT_FOUND", "浏览器结果不存在或已过期", 404)
        return _record_result(record)


class BrowserReadService:
    """保持权限与存储责任在序列，浏览器热会话在执行器中。"""

    def __init__(self, factory: async_sessionmaker[AsyncSession], settings: Settings) -> None:
        """注入数据库与部署级试点配置。"""
        self.factory = factory
        self.settings = settings

    def availability(self) -> BrowserAvailability:
        """只向前端公开已经启用且具备配置的模式。"""
        local = self.settings.browser_pilot_enabled
        cloud = local and bool(
            self.settings.browser_runner_url and self.settings.browser_runner_token.get_secret_value()
        )
        return BrowserAvailability(local_enabled=local, cloud_enabled=cloud)

    def _require(self, *, cloud: bool = False) -> None:
        """关闭试点时同样阻止直接调用接口。"""
        enabled = self.availability()
        if not (enabled.cloud_enabled if cloud else enabled.local_enabled):
            raise ApplicationError("BROWSER_DISABLED", "当前部署未启用此浏览器模式", 404)

    def _target(self, value: str) -> str:
        """只读取部署批准的试点来源，结果地址与导航使用不同的表示。"""
        result = page_url(value)
        if page_origin(result) != page_origin(self.settings.browser_origin):
            raise ApplicationError("BROWSER_ORIGIN_FORBIDDEN", "该页面不属于已授权的浏览器试点站点", 403)
        return result

    async def create_pairing(self, scope: ResourceScope) -> BrowserPairingView:
        """创建高熵的一次性配对码并清理已经失效的试点数据。"""
        self._require()
        code = token_urlsafe(18)
        expires = _now() + PAIRING_TTL
        async with self.factory.begin() as db:
            await db.execute(delete(BrowserRecord).where(BrowserRecord.expires_at <= _now()))
            db.add(BrowserRecord(
                workspace_id=scope.workspace_id, user_id=scope.user_id, kind="pairing",
                lookup=_digest(code), payload={}, expires_at=expires,
            ))
        return BrowserPairingView(code=code, expires_at=expires)

    async def _membership(self, db: AsyncSession, workspace: UUID, user: UUID) -> User:
        """设备写入结果前仍检查配对账号与空间的当前可用性。"""
        account = await db.scalar(
            select(User)
            .join(WorkspaceMembership, WorkspaceMembership.user_id == User.id)
            .join(Workspace, Workspace.id == WorkspaceMembership.workspace_id)
            .where(
                User.id == user, User.status == "active", User.must_change_password.is_(False),
                Workspace.id == workspace, Workspace.status == "active", WorkspaceMembership.status == "active",
            )
        )
        if account is None:
            raise ApplicationError("BROWSER_DEVICE_UNAVAILABLE", "浏览器设备授权已失效", 401)
        return account

    async def claim_pairing(self, request: BrowserClaim) -> BrowserDeviceReceipt:
        """原子消费配对码，保证并发请求中只有一方取得设备凭据。"""
        self._require()
        if not 20 <= len(request.code.get_secret_value()) <= 64:
            raise ApplicationError("BROWSER_PAIRING_INVALID", "配对码无效或已过期", 401)
        token = token_urlsafe(32)
        device = uuid4()
        async with self.factory.begin() as db:
            row = (await db.execute(
                delete(BrowserRecord).where(
                    BrowserRecord.kind == "pairing", BrowserRecord.expires_at > _now(),
                    BrowserRecord.lookup == _digest(request.code.get_secret_value()),
                ).returning(BrowserRecord.workspace_id, BrowserRecord.user_id)
            )).one_or_none()
            if row is None:
                raise ApplicationError("BROWSER_PAIRING_INVALID", "配对码无效或已过期", 401)
            account = await self._membership(db, row.workspace_id, row.user_id)
            db.add(BrowserRecord(
                id=device, workspace_id=row.workspace_id, user_id=row.user_id, kind="device",
                lookup=_digest(token), expires_at=_now() + DEVICE_TTL,
                payload={"name": request.name, "session_version": account.session_version},
            ))
        return BrowserDeviceReceipt(device_id=device, token=token)

    async def _save_result(
        self, db: AsyncSession, workspace: UUID, user: UUID, snapshot: BrowserSnapshot, *, mode: str
    ) -> BrowserResult:
        """保存字段结果，并移除来源中的查询和片段。"""
        self._target(snapshot.url)
        row = BrowserRecord(
            workspace_id=workspace, user_id=user, kind="result", expires_at=_now() + READ_TTL,
            payload={**snapshot.model_dump(), "url": page_url(snapshot.url, redact=True), "mode": mode},
        )
        db.add(row)
        await db.flush()
        return _record_result(row)

    async def save_local(self, token: str, snapshot: BrowserSnapshot) -> BrowserResult:
        """由设备凭据决定用户边界，扩展无需接触序列会话 Cookie。"""
        self._require()
        async with self.factory.begin() as db:
            device = await self.authorized_device(db, token)
            return await self._save_result(db, device.workspace_id, device.user_id, snapshot, mode="local")

    async def authorized_device(self, db: AsyncSession, token: str) -> BrowserRecord:
        """配对设备借用同一身份校验规则访问浏览器任务。"""
        self._require()
        if not 32 <= len(token) <= 64:
            raise ApplicationError("BROWSER_DEVICE_UNAVAILABLE", "浏览器设备授权已失效", 401)
        device = await db.scalar(select(BrowserRecord).where(
            BrowserRecord.kind == "device", BrowserRecord.lookup == _digest(token),
            BrowserRecord.expires_at > _now(),
        ))
        if device is None:
            raise ApplicationError("BROWSER_DEVICE_UNAVAILABLE", "浏览器设备授权已失效", 401)
        user = await self._membership(db, device.workspace_id, device.user_id)
        if user.session_version != device.payload.get("session_version"):
            raise ApplicationError("BROWSER_DEVICE_UNAVAILABLE", "账号凭据已变更，请重新配对", 401)
        return device

    async def local_results(self, scope: ResourceScope) -> list[BrowserResult]:
        """列出当前用户最近的本机读取结果。"""
        self._require()
        async with self.factory() as db:
            records = await db.scalars(
                _owned(scope, "result").where(BrowserRecord.payload["mode"].astext == "local")
                .order_by(BrowserRecord.created_at.desc()).limit(MAX_LOCAL_RESULTS)
            )
            return [_record_result(row) for row in records]

    async def cloud_sessions(self, scope: ResourceScope) -> list[BrowserCloudView]:
        """问答刷新后可重新选择该账号仍有效的云端会话。"""
        self._require(cloud=True)
        async with self.factory() as db:
            rows = await db.scalars(_owned(scope, "cloud").order_by(BrowserRecord.created_at.desc()).limit(10))
            return [self._cloud_view(row) for row in rows]

    async def _runner(
        self, method: str, path: str, *, body: dict[str, Any] | None = None
    ) -> httpx.Response:
        """浏览器控制端留在内网，只记录稳定错误分类。"""
        try:
            async with httpx.AsyncClient(timeout=12, trust_env=False) as client:
                response = await client.request(
                    method, f"{self.settings.browser_runner_url.rstrip('/')}{path}", json=body,
                    headers={"Authorization": f"Bearer {self.settings.browser_runner_token.get_secret_value()}"},
                )
        except httpx.TimeoutException as exc:
            raise ApplicationError("BROWSER_RUNNER_TIMEOUT", "等待云浏览器执行器响应超时", 504) from exc
        except httpx.RequestError as exc:
            raise ApplicationError("BROWSER_RUNNER_UNAVAILABLE", "云浏览器执行器暂时不可用", 502) from exc
        if response.status_code in (404, 410):
            raise ApplicationError("BROWSER_SESSION_GONE", "云浏览器会话已结束，请重新打开", 410)
        if response.status_code in (403, 409, 422, 502, 504):
            try:
                code = response.json().get("code")
            except (AttributeError, ValueError):
                code = None
            if code == "login_required":
                raise ApplicationError("BROWSER_LOGIN_REQUIRED", "请在云端浏览器完成站点登录", 409)
            if code == "permission_denied":
                raise ApplicationError("BROWSER_PERMISSION_DENIED", "当前站点账号没有权限读取此页面", 403)
            if code == "page_connection_failed":
                raise ApplicationError("BROWSER_SITE_UNREACHABLE", "云浏览器无法连接目标网站", 502)
            if code in ("page_load_timeout", "browser_start_timeout"):
                message = "目标页面加载或操作超时" if code == "page_load_timeout" else "启动云浏览器超时"
                raise ApplicationError("BROWSER_LOAD_TIMEOUT", message, 504)
            if response.status_code in (403, 409, 422):
                message = {
                    "columns_not_found": "指定字段在当前页面尚未找到，请核对页面与字段名称",
                    "unreadable_table": "当前页面没有找到能读取指定列的唯一表格",
                    "unreadable_form": "当前页面找不到符合拟填内容的唯一表单，请核对字段和选项",
                }.get(str(code), "当前页面未就绪，请核对登录状态与页面内容")
                raise ApplicationError("BROWSER_PAGE_NOT_READY", message, 409)
        if not response.is_success or len(response.content) > MAX_WORKER_RESPONSE:
            raise ApplicationError("BROWSER_RUNNER_UNAVAILABLE", "云浏览器执行器暂时不可用", 502)
        return response

    async def workflow_cloud(
        self, scope: ResourceScope, identifier: UUID, action: BrowserPageAction | None, *, initial: bool,
        step_id: UUID, table_focus: list[str],
    ) -> BrowserWorkflowState:
        """执行一个浏览器查询步骤，返回经过验证和脱敏的观测。"""
        async with self.factory() as db:
            await self._cloud(db, scope, identifier)
        response = await self._runner("POST", f"/sessions/{identifier}/workflow", body={
            "initial": initial, "step_id": str(step_id),
            "action": action.model_dump() if action is not None else None, "table_focus": table_focus,
        })
        result = self._response_data(response)
        url = self._target(str(result.pop("document_url", "")))
        try:
            return BrowserWorkflowState.model_validate({**result, "url": page_url(url, redact=True)})
        except ValidationError as exc:
            raise ApplicationError("BROWSER_RUNNER_RESPONSE", "云浏览器步骤结果格式异常", 502) from exc

    async def check_task_cloud_ready(self, scope: ResourceScope, identifier: UUID, *, initial: bool) -> None:
        """通过服务端检测当前所有者的原会话已进入登录后的目标页面。"""
        async with self.factory() as db:
            await self._cloud(db, scope, identifier)
        response = await self._runner("POST", f"/sessions/{identifier}/ready", body={"initial": initial})
        if self._response_data(response).get("ready") is not True:
            raise ApplicationError("BROWSER_RUNNER_RESPONSE", "云浏览器返回的登录状态无法验证", 502)

    @staticmethod
    def _response_data(response: httpx.Response) -> dict[str, Any]:
        """执行器返回异常时避免将内部数据交给用户或日志。"""
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            raise ApplicationError("BROWSER_RUNNER_RESPONSE", "云浏览器返回格式异常", 502)
        return payload

    def _cloud_view(self, row: BrowserRecord) -> BrowserCloudView:
        """站点登录 URL 可能含凭据，因此只保留用户原先指定的来源。"""
        return BrowserCloudView.model_validate({
            "id": row.id, "url": page_url(row.payload["target"], redact=True),
            "title": row.payload.get("title", ""), "status": row.payload.get("status", "active"),
        })

    def _cipher(self) -> Fernet:
        """保存登录态使用独立的部署密钥，未配置时只支持临时会话。"""
        try:
            return Fernet(self.settings.browser_state_key.get_secret_value().encode())
        except ValueError as exc:
            raise ApplicationError("BROWSER_STATE_DISABLED", "当前部署未配置加密登录状态", 409) from exc

    def _login_key(self, scope: ResourceScope, account: str) -> str:
        """保存与恢复必须匹配同一站点、账号和用户。"""
        site = self.settings.browser_origin
        return _digest(f"browser-state:{scope.workspace_id}:{scope.user_id}:{site}:{account}")

    async def start_cloud(self, scope: ResourceScope, body: BrowserCloudStart) -> BrowserCloudView:
        """分配一个已绑定用户的独立浏览器会话，按授权恢复登录态。"""
        self._require(cloud=True)
        target = self._target(body.url)
        state: dict[str, Any] | None = None
        if body.reuse and body.account:
            cipher = self._cipher()
            async with self.factory() as db:
                login = await db.scalar(_owned(scope, "login").where(
                    BrowserRecord.lookup == self._login_key(scope, body.account)
                ))
                if login is not None:
                    try:
                        state = json.loads(cipher.decrypt(login.payload["ciphertext"].encode()))
                    except (InvalidToken, ValueError) as exc:
                        raise ApplicationError(
                            "BROWSER_STATE_INVALID", "保存的登录状态无效，请断开后重新登录", 409
                        ) from exc
        return await self.open_task_cloud(
            scope, target, body.columns, state=state, account=body.account, reuse=body.reuse,
        )

    async def open_task_cloud(
        self, scope: ResourceScope, url: str, columns: list[str], *,
        state: dict[str, Any] | None = None, account: str | None = None, reuse: bool = False,
    ) -> BrowserCloudView:
        """为读取或表单预览建立经过部署方来源校验的同一类会话。"""
        self._require(cloud=True)
        target = self._target(url)
        identifier = uuid4()
        response = await self._runner("POST", "/sessions", body={
            "id": str(identifier), "url": target, "storage_state": state,
        })
        data = self._response_data(response)
        async with self.factory.begin() as db:
            record = BrowserRecord(
                id=identifier, workspace_id=scope.workspace_id, user_id=scope.user_id, kind="cloud",
                expires_at=_now() + CLOUD_TTL, payload={
                    "target": target, "columns": columns, "account": account, "reuse": reuse,
                    "status": "active", "title": str(data.get("title", ""))[:240],
                },
            )
            db.add(record)
            return self._cloud_view(record)

    async def _cloud(
        self, db: AsyncSession, scope: ResourceScope, identifier: UUID, *, lock: bool = False
    ) -> BrowserRecord:
        """先校验所有权，再查执行器，避免会话编号成为访问凭据。"""
        self._require(cloud=True)
        query = _owned(scope, "cloud").where(BrowserRecord.id == identifier)
        row = await db.scalar(query.with_for_update() if lock else query)
        if row is None:
            raise ApplicationError("BROWSER_NOT_FOUND", "云浏览器会话不存在或已过期", 404)
        return row

    async def cloud_view(self, scope: ResourceScope, identifier: UUID) -> BrowserCloudView:
        """读取任务归属下的云端会话概况。"""
        async with self.factory() as db:
            return self._cloud_view(await self._cloud(db, scope, identifier))

    async def frame(self, scope: ResourceScope, identifier: UUID) -> tuple[bytes, str | None]:
        """每次请求画面都要经过当前用户身份和会话归属校验。"""
        async with self.factory() as db:
            await self._cloud(db, scope, identifier)
        response = await self._runner("GET", f"/sessions/{identifier}/frame")
        if response.headers.get("content-type", "").split(";")[0] != "image/jpeg":
            raise ApplicationError("BROWSER_RUNNER_RESPONSE", "云浏览器画面格式异常", 502)
        login_state = response.headers.get("X-Sequence-Browser-Login")
        return response.content, login_state if login_state in {"waiting", "changed"} else None

    async def cloud_input(
        self, scope: ResourceScope, identifier: UUID, action: BrowserInput
    ) -> BrowserCloudView:
        """接管操作只允许会话所有者手动触发，输入文本仅传给执行器。"""
        async with self.factory.begin() as db:
            row = await self._cloud(db, scope, identifier, lock=True)
            if row.payload.get("status") != "active":
                raise ApplicationError("BROWSER_READ_FINISHED", "已完成读取，请重新打开会话再接管", 409)
            body = action.model_dump()
            if isinstance(action, BrowserText):
                body["text"] = action.text.get_secret_value()
            data = self._response_data(await self._runner("POST", f"/sessions/{identifier}/input", body=body))
            row.payload = {**row.payload, "title": str(data.get("title", ""))[:240]}
            return self._cloud_view(row)

    async def _remember(
        self, db: AsyncSession, scope: ResourceScope, identifier: UUID, account: str
    ) -> None:
        """在页面账号已核对后保存可撤销的加密登录态。"""
        data = self._response_data(await self._runner("GET", f"/sessions/{identifier}/state"))
        state = data.get("storage_state")
        if not isinstance(state, dict):
            raise ApplicationError("BROWSER_RUNNER_RESPONSE", "云浏览器登录状态格式异常", 502)
        encrypted = self._cipher().encrypt(json.dumps(state, separators=(",", ":")).encode()).decode()
        expiration = _now() + LOGIN_TTL
        await db.execute(insert(BrowserRecord).values(
            id=uuid4(), workspace_id=scope.workspace_id, user_id=scope.user_id, kind="login",
            lookup=self._login_key(scope, account), payload={"ciphertext": encrypted}, expires_at=expiration,
        ).on_conflict_do_update(
            index_elements=[BrowserRecord.lookup],
            set_={"payload": {"ciphertext": encrypted}, "expires_at": expiration},
        ))

    async def read_cloud(self, scope: ResourceScope, identifier: UUID) -> BrowserResult:
        """核对页面与站点账号，再将只读数据保存为可引用的结果。"""
        async with self.factory.begin() as db:
            row = await self._cloud(db, scope, identifier, lock=True)
            if row.payload.get("result"):
                saved = await db.scalar(_owned(scope, "result").where(BrowserRecord.id == UUID(row.payload["result"])))
                if saved is not None:
                    return _record_result(saved)
            data = self._response_data(await self._runner(
                "POST", f"/sessions/{identifier}/read", body={"columns": row.payload["columns"]},
            ))
            try:
                snapshot = BrowserSnapshot.model_validate(data)
            except ValidationError as exc:
                raise ApplicationError("BROWSER_RUNNER_RESPONSE", "云浏览器读取结果格式异常", 502) from exc
            actual = self._target(snapshot.url)
            if urlsplit(actual).path.rstrip("/") != urlsplit(row.payload["target"]).path.rstrip("/"):
                raise ApplicationError("BROWSER_WRONG_PAGE", "请返回任务指定页面后再读取", 409)
            account = data.get("account")
            expected = row.payload.get("account")
            if not isinstance(account, str) or not account.strip() or (expected and expected != account):
                raise ApplicationError("BROWSER_ACCOUNT_MISMATCH", "请先登录任务指定的测试站点账号", 409)
            if row.payload.get("reuse") and expected:
                await self._remember(db, scope, identifier, expected)
            result = await self._save_result(db, scope.workspace_id, scope.user_id, snapshot, mode="cloud")
            row.payload = {**row.payload, "title": snapshot.title, "status": "read", "result": str(result.id)}
            return result

    async def overview_cloud(self, scope: ResourceScope, identifier: UUID) -> BrowserPageOverview:
        """从已授权云端会话读取页面概览，保留完整地址供任务复核。"""
        async with self.factory() as db:
            await self._cloud(db, scope, identifier)
        response = await self._runner("POST", f"/sessions/{identifier}/overview", body={})
        try:
            return BrowserPageOverview.model_validate(self._response_data(response))
        except ValidationError as exc:
            raise ApplicationError("BROWSER_RUNNER_RESPONSE", "云浏览器概览结果格式异常", 502) from exc

    async def preview_cloud(
        self, scope: ResourceScope, identifier: UUID, fields: list[BrowserField],
    ) -> BrowserFormPreview:
        """核对远端页面的表单控件，预览拟填数据。"""
        async with self.factory() as db:
            target = (await self._cloud(db, scope, identifier)).payload["target"]
        response = await self._runner("POST", f"/sessions/{identifier}/preview", body={
            "fields": [field.model_dump() for field in fields],
        })
        try:
            preview = BrowserFormPreview.model_validate(self._response_data(response))
        except ValidationError as exc:
            raise ApplicationError("BROWSER_RUNNER_RESPONSE", "云浏览器返回的预览格式异常", 502) from exc
        actual = self._target(preview.url)
        if urlsplit(actual).path.rstrip("/") != urlsplit(target).path.rstrip("/") or preview.fields != fields:
            raise ApplicationError("BROWSER_RUNNER_RESPONSE", "云浏览器返回的页面或字段与请求不同", 502)
        return preview.model_copy(update={"url": page_url(actual, redact=True)})

    async def close_cloud(self, scope: ResourceScope, identifier: UUID) -> None:
        """先停止所有前端访问，再通知执行器释放浏览器。"""
        async with self.factory.begin() as db:
            row = await self._cloud(db, scope, identifier, lock=True)
            await db.delete(row)
        try:
            await self._runner("DELETE", f"/sessions/{identifier}")
        except ApplicationError as exc:
            if exc.code != "BROWSER_SESSION_GONE":
                raise

    async def revoke_login(self, scope: ResourceScope, account: str) -> None:
        """注销缓存的登录态，并关闭仍使用该记住账号的会话。"""
        self._require(cloud=True)
        async with self.factory.begin() as db:
            rows = await db.scalars(_owned(scope, "cloud").where(
                BrowserRecord.payload["account"].astext == account.strip(),
                BrowserRecord.payload["reuse"].astext == "true",
            ).with_for_update())
            identifiers = [row.id for row in rows]
            await db.execute(delete(BrowserRecord).where(
                BrowserRecord.workspace_id == scope.workspace_id, BrowserRecord.user_id == scope.user_id,
                BrowserRecord.kind == "login", BrowserRecord.lookup == self._login_key(scope, account.strip()),
            ))
            for identifier in identifiers:
                await db.execute(delete(BrowserRecord).where(BrowserRecord.id == identifier))
        for identifier in identifiers:
            try:
                await self._runner("DELETE", f"/sessions/{identifier}")
            except ApplicationError as exc:
                if exc.code != "BROWSER_SESSION_GONE":
                    raise
