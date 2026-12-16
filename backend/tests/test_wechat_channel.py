"""微信渠道：扫码确认、去重、-14、24 小时窗口、审批回复和越权切空间。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from app.channels.crypto import ChannelCrypto
from app.channels.handler import PARTIAL_NOTICE, InboundHandler
from app.channels.ilink import ILinkMessage, QrCode, QrStatus, UpdatesPage
from app.channels.records import AccountRecord, ApprovalTicket, BindSessionRecord, PeerLink, RunDelivery
from app.channels.runtime import TOKEN_RETRY_SECONDS, ChannelRuntime, poll_wait_seconds
from app.channels.service import ChannelService
from app.core.config import Settings
from app.core.errors import ApplicationError
from app.schemas.auth import ResourceScope
from app.schemas.chat import MessageView, RunSnapshot, RunView
from app.services.approvals import ApprovalNotice


async def test_deployment_channel_key_survives_restart(tmp_path: Path) -> None:
    """空安装自动保存密钥，已有绑定重启后仍能解密，显式密钥优先。"""
    path = tmp_path / ".enterprise-agent" / "wechat-token.key"
    settings = _settings(channel_token_key=SecretStr(""), channel_token_key_file=path)
    factory = MagicMock()
    factory.return_value.__aenter__.return_value.scalar = AsyncMock(return_value=False)

    first = await ChannelCrypto.load(settings, factory)
    ciphertext = first.encrypt("fixture-bot-token")
    stored_key = path.read_bytes()

    factory.reset_mock()
    restarted = await ChannelCrypto.load(settings, factory)
    assert restarted.decrypt(ciphertext) == "fixture-bot-token"
    factory.assert_not_called()

    override_key = Fernet.generate_key()
    override = settings.model_copy(update={"channel_token_key": SecretStr(override_key.decode())})
    explicit = await ChannelCrypto.load(override, factory)
    assert Fernet(override_key).decrypt(explicit.encrypt("fixture-bot-token").encode()) == b"fixture-bot-token"
    assert path.read_bytes() == stored_key


async def test_missing_channel_key_does_not_replace_key_for_existing_bindings(tmp_path: Path) -> None:
    """数据库从备份还原后，缺失密钥时等待管理员恢复原密钥。"""
    path = tmp_path / "wechat-token.key"
    settings = _settings(channel_token_key=SecretStr(""), channel_token_key_file=path)
    factory = MagicMock()
    factory.return_value.__aenter__.return_value.scalar = AsyncMock(return_value=True)

    assert not (await ChannelCrypto.load(settings, factory)).configured
    assert not path.exists()


class MemoryStore:
    """测试用的渠道存储，覆盖绑定和入站这两条路径。"""

    def __init__(self, crypto: ChannelCrypto) -> None:
        """准备空表。

        Args:
            crypto: 与服务相同的加密器，用来回读 token。
        """
        self.crypto = crypto
        self.sessions: dict[UUID, BindSessionRecord] = {}
        self.accounts: dict[UUID, AccountRecord] = {}
        self.ciphertext: dict[UUID, str] = {}
        self.seen: set[tuple[UUID, str]] = set()
        self.inbound_reasons: dict[tuple[UUID, str], str | None] = {}
        self.peers: dict[tuple[UUID, UUID, str], PeerLink] = {}
        self.outbounds: list[tuple[str, str | None, UUID | None, str]] = []
        self.codes: dict[tuple[UUID, str], ApprovalTicket] = {}
        self.workspaces: list[UUID] = []
        self.deliveries: dict[UUID, object] = {}
        self.skipped: list[tuple[UUID, datetime, str, str]] = []

    async def create_bind_session(
        self, user_id: UUID, workspace_id: UUID, qrcode: str, image: str, baseurl: str
    ) -> BindSessionRecord:
        """保存二维码会话。"""
        session = BindSessionRecord(uuid4(), user_id, workspace_id, qrcode, image, baseurl, "pending", 0, None)
        self.sessions[session.id] = session
        return session

    async def get_bind_session(self, user_id: UUID, session_id: UUID) -> BindSessionRecord:
        """读取会话。"""
        session = self.sessions[session_id]
        assert session.user_id == user_id
        return session

    async def confirm_bind(
        self, session_id: UUID, user_id: UUID, *, bot_id: str, ilink_user_id: str, baseurl: str, ciphertext: str
    ) -> AccountRecord:
        """确认后保存密文，并让后续读取能解密。"""
        session = self.sessions[session_id]
        account = AccountRecord(
            id=uuid4(),
            user_id=user_id,
            workspace_id=session.workspace_id,
            channel_type="ilink",
            ilink_bot_id=bot_id,
            ilink_user_id=ilink_user_id,
            baseurl=baseurl,
            updates_cursor="",
            status="active",
            paused_until=None,
            created_at=datetime.now(UTC),
            token=self.crypto.decrypt(ciphertext),
        )
        self.accounts[account.id] = account
        self.ciphertext[account.id] = ciphertext
        session.status = "confirmed"
        session.account_id = account.id
        return account

    async def get_account(self, account_id: UUID) -> AccountRecord | None:
        """读取账号。"""
        return self.accounts.get(account_id)

    async def mark_paused(self, account_id: UUID, until: datetime) -> None:
        """记录 -14 暂停。"""
        account = self.accounts[account_id]
        account.status = "paused"
        account.paused_until = until

    async def mark_active(self, account_id: UUID) -> None:
        """暂停结束后恢复为可轮询。"""
        account = self.accounts[account_id]
        account.status = "active"
        account.paused_until = None

    async def save_cursor(self, account_id: UUID, cursor: str) -> None:
        """保存游标。"""
        self.accounts[account_id].updates_cursor = cursor

    async def record_inbound(
        self, account_id: UUID, message_id: str, peer_id: str, status: str, reason: str | None, excerpt: str
    ) -> bool:
        """按 message_id 去重。"""
        del peer_id, status, excerpt
        if not message_id:
            return False
        key = (account_id, message_id)
        if key in self.seen and not (
            reason == "handling" and self.inbound_reasons.get(key) in {"handling", "partial_wait", "partial_notified"}
        ):
            return False
        self.seen.add(key)
        self.inbound_reasons[key] = reason
        return True

    async def finish_inbound(self, account_id: UUID, message_id: str) -> None:
        """模拟派发完成标记。"""
        self.inbound_reasons[(account_id, message_id)] = None

    async def pending_partials(self, account_id: UUID, before: datetime) -> list[tuple[str, str]]:
        """替身将未完成态视为已到提醒时间，不代替真实数据库的时间筛选验证。"""
        del before
        return [
            (message_id, "wx-user")
            for (current, message_id), reason in self.inbound_reasons.items()
            if current == account_id and reason == "partial_wait"
        ]

    async def finish_partial_notice(self, account_id: UUID, message_id: str) -> None:
        """模拟提醒后的状态，完成态仍可覆盖。"""
        self.inbound_reasons[(account_id, message_id)] = "partial_notified"

    async def touch_inbound(
        self, account_id: UUID, workspace_id: UUID, peer_id: str, context_token: str, at: datetime
    ) -> PeerLink:
        """刷新窗口。"""
        current = self.peers.get((account_id, workspace_id, peer_id))
        link = PeerLink(
            account_id,
            workspace_id,
            peer_id,
            None if current is None else current.conversation_id,
            context_token or ("" if current is None else current.context_token),
            at,
            None if current is None else current.reminder_for_inbound_at,
        )
        self.peers[(account_id, workspace_id, peer_id)] = link
        return link

    async def get_peer(self, account_id: UUID, workspace_id: UUID, peer_id: str) -> PeerLink | None:
        """读取对端。"""
        return self.peers.get((account_id, workspace_id, peer_id))

    async def set_conversation(
        self, account_id: UUID, workspace_id: UUID, peer_id: str, conversation_id: UUID
    ) -> PeerLink:
        """绑定对话。"""
        current = self.peers.get((account_id, workspace_id, peer_id))
        link = PeerLink(
            account_id,
            workspace_id,
            peer_id,
            conversation_id,
            "" if current is None else current.context_token,
            None if current is None else current.last_inbound_at,
            None if current is None else current.reminder_for_inbound_at,
        )
        self.peers[(account_id, workspace_id, peer_id)] = link
        return link

    async def set_workspace(self, account_id: UUID, workspace_id: UUID) -> None:
        """记录空间切换。"""
        self.accounts[account_id].workspace_id = workspace_id
        self.workspaces.append(workspace_id)

    async def activate_conversation(
        self, account_id: UUID, workspace_id: UUID, peer_id: str, conversation_id: UUID
    ) -> None:
        """推送成功后把微信后续回复切到来源对话。"""
        await self.set_workspace(account_id, workspace_id)
        await self.set_conversation(account_id, workspace_id, peer_id, conversation_id)

    async def latest_peer(self, account_id: UUID) -> PeerLink | None:
        """取最近入站。"""
        rows = [item for item in self.peers.values() if item.account_id == account_id and item.last_inbound_at]
        if not rows:
            return None
        return max(rows, key=lambda item: item.last_inbound_at or datetime.min.replace(tzinfo=UTC))

    async def log_outbound(
        self, account_id: UUID, peer_id: str, status: str, reason: str | None, run_id: UUID | None, excerpt: str
    ) -> None:
        """记录出站。"""
        del peer_id
        self.outbounds.append((status, reason, run_id, excerpt))
        if status == "skipped":
            self.skipped.append((account_id, datetime.now(UTC), reason or "", excerpt))

    async def outbound_exists(self, run_id: UUID, account_id: UUID | None = None) -> bool:
        """是否已经为该运行出站。"""
        return any(item[2] == run_id for item in self.outbounds)

    async def find_approval_code(self, account_id: UUID, code: str) -> ApprovalTicket | None:
        """查找确认码。"""
        return self.codes.get((account_id, code))

    async def list_pending_codes(self, account_id: UUID) -> list[ApprovalTicket]:
        """列出仍待处理的确认码。"""
        return [ticket for (owner, _code), ticket in self.codes.items() if owner == account_id]

    async def clear_welcome(self, account_id: UUID) -> None:
        """欢迎语只发一次。"""
        if account_id in self.accounts:
            self.accounts[account_id].welcome_pending = False

    async def mark_reminder(self, account_id: UUID, workspace_id: UUID, peer_id: str, inbound_at: datetime) -> None:
        """标记本窗口已提醒。"""
        current = self.peers[(account_id, workspace_id, peer_id)]
        self.peers[(account_id, workspace_id, peer_id)] = PeerLink(
            current.account_id,
            current.workspace_id,
            current.peer_id,
            current.conversation_id,
            current.context_token,
            current.last_inbound_at,
            inbound_at,
        )

    async def list_skipped(self, account_id: UUID, limit: int = 10) -> list[tuple[datetime, str, str]]:
        """最近未推送的记录。"""
        rows = [(created, reason, excerpt) for owner, created, reason, excerpt in self.skipped if owner == account_id]
        return rows[:limit]

    async def consume_approval_code(self, account_id: UUID, code: str) -> None:
        """用掉确认码。"""
        self.codes.pop((account_id, code), None)

    async def account_for_user(self, user_id: UUID, channel_type: str = "ilink") -> AccountRecord | None:
        """按用户和渠道查找未解绑账号。"""
        for account in self.accounts.values():
            if account.user_id == user_id and account.status != "unbound" and account.channel_type == channel_type:
                return account
        return None

    async def run_delivery(self, run_id: UUID):  # type: ignore[no-untyped-def]
        """返回测试预设的运行投递材料。"""
        return self.deliveries.get(run_id)

    async def issue_approval_code(self, account_id: UUID, notice: object) -> str:
        """签发固定短码。"""
        from app.services.approvals import ApprovalNotice

        assert isinstance(notice, ApprovalNotice)
        self.codes[(account_id, "ZX23")] = ApprovalTicket(
            "ZX23", account_id, notice.approval_id, notice.run_id, notice.workspace_id
        )
        return "ZX23"

    async def list_user_accounts(self, user_id: UUID, channel_type: str | None = None) -> list[AccountRecord]:
        """列出未解绑账号。"""
        rows = [item for item in self.accounts.values() if item.user_id == user_id and item.status != "unbound"]
        if channel_type is None:
            return rows
        return [item for item in rows if item.channel_type == channel_type]

    async def unbind(self, user_id: UUID, account_id: UUID) -> None:
        """标记解绑。"""
        account = self.accounts[account_id]
        assert account.user_id == user_id
        account.status = "unbound"
        account.token = ""

    async def refresh_bind(self, session_id: UUID, user_id: UUID, qrcode: str, image: str) -> BindSessionRecord:
        """换一张二维码。"""
        session = self.sessions[session_id]
        assert session.user_id == user_id
        session.qrcode = qrcode
        session.qrcode_img_content = image
        session.refresh_count += 1
        session.status = "pending"
        return session


class FakeILink:
    """记录发送，并按脚本返回长轮询或扫码结果。"""

    def __init__(self) -> None:
        """准备空的收发记录。"""
        self.sent: list[str] = []
        self.typing: list[bool] = []
        self.calls = 0
        self.page = UpdatesPage([], "", False, None)
        self.qr_status = QrStatus("wait")
        self.fail_sends = 0

    async def get_updates(self, account: AccountRecord, timeout_seconds: float | None = None) -> UpdatesPage:
        """返回预设页。"""
        del timeout_seconds
        self.calls += 1
        return self.page

    async def send_text(self, account: AccountRecord, to_user_id: str, context_token: str, text: str) -> None:
        """记下正文。fail_sends 大于 0 时先失败一次。"""
        del account, to_user_id, context_token
        if self.fail_sends > 0:
            self.fail_sends -= 1
            raise RuntimeError("发送失败")
        self.sent.append(text)

    async def send_typing(self, account: AccountRecord, to_user_id: str, context_token: str, active: bool) -> None:
        """记录输入状态，微信不应额外发送。"""
        self.typing.append(active)
        del account, to_user_id, context_token, active

    async def get_bot_qrcode(self, baseurl: str) -> QrCode:
        """返回固定二维码。"""
        del baseurl
        return QrCode("qr-1", "https://example.test/qr.png")

    async def get_qrcode_status(self, qrcode: str, baseurl: str, verify_code: str | None = None) -> QrStatus:
        """返回预设扫码状态。"""
        del qrcode, baseurl, verify_code
        return self.qr_status


class FakeChat:
    """计数创建的运行，并立刻给出完成快照。"""

    def __init__(self) -> None:
        """从零开始计数。"""
        self.runs = 0

    async def ensure_ready(self) -> None:
        """测试里不申请数据库锁。"""

    async def create_conversation(self, scope: ResourceScope, title: str) -> UUID:
        """返回新对话。"""
        del scope, title
        return uuid4()

    async def create_run(
        self, scope: ResourceScope, conversation_id: UUID, content: str, idempotency_key: str
    ) -> RunSnapshot:
        """记一次运行并返回 pending。"""
        del scope, conversation_id, content, idempotency_key
        self.runs += 1
        return _snapshot(uuid4(), "pending", "")

    def schedule(self, run_id: UUID, request_id: str) -> None:
        """调度在测试里是空操作。"""
        del run_id, request_id

    async def snapshot(self, run_id: UUID) -> RunSnapshot:
        """回复任务一读到快照就是完成。"""
        return _snapshot(run_id, "completed", "模型回复")

    async def activity(self, run_id: UUID) -> str:
        """默认没有进行中的工具。"""
        del run_id
        return ""


class FakeAgents:
    """没有可切换的自定义 Agent。"""

    async def list_agents(self, scope: ResourceScope) -> list[tuple[UUID, str]]:
        """返回空列表。"""
        del scope
        return []

    async def switch(self, scope: ResourceScope, conversation_id: UUID, agent_id: UUID | None) -> None:
        """测试不切换。"""
        del scope, conversation_id, agent_id


class FakeMembers:
    """按构造参数决定空间是否允许进入。"""

    def __init__(self, *, found: bool, allowed: bool) -> None:
        """保存检查结果。

        Args:
            found: 空间是否存在。
            allowed: 用户是否是成员。
        """
        self.found = found
        self.allowed = allowed

    async def resolve(self, user_id: UUID, slug: str):  # type: ignore[no-untyped-def]
        """返回预设资格。"""
        del user_id, slug
        from app.channels.records import WorkspaceGate

        return WorkspaceGate(self.found, self.allowed, uuid4(), "其他空间")


class FakeApprovals:
    """记录审批决定，或抛出权限错误。"""

    def __init__(self, error: ApplicationError | None = None) -> None:
        """准备调用记录。

        Args:
            error: 若设置，则 decide 抛出该错误。
        """
        self.error = error
        self.calls: list[tuple[str, str | None]] = []

    async def decide(
        self, scope: ResourceScope, run_id: UUID, approval_id: UUID, decision: str, comment: str | None
    ) -> str:
        """记录决定。"""
        del scope, run_id, approval_id
        if self.error is not None:
            raise self.error
        self.calls.append((decision, comment))
        return "approved" if decision == "approve" else "rejected"


def _settings(**overrides: object) -> Settings:
    """构造不读 .env 的配置。

    Args:
        overrides: 覆盖字段。

    Returns:
        测试配置。
    """
    payload: dict[str, object] = {
        "_env_file": None,
        "environment": "test",
        "task_scheduler_enabled": False,
        "schedule_enabled": False,
        "knowledge_enabled": False,
        "channel_token_key": SecretStr(Fernet.generate_key().decode()),
    }
    payload.update(overrides)
    return Settings(**payload)  # type: ignore[arg-type]


def _account(settings_user: UUID | None = None) -> AccountRecord:
    """构造绑定账号。

    Args:
        settings_user: 可选用户标识。

    Returns:
        活跃账号。
    """
    return AccountRecord(
        id=uuid4(),
        user_id=settings_user or uuid4(),
        workspace_id=uuid4(),
        channel_type="ilink",
        ilink_bot_id="bot-1",
        ilink_user_id="wx-user",
        baseurl="https://ilinkai.weixin.qq.com",
        updates_cursor="",
        status="active",
        paused_until=None,
        created_at=datetime.now(UTC),
        token="bot-token",
    )


def _message(text: str, message_id: str = "100", state: int | None = 2) -> ILinkMessage:
    """构造绑定用户发来的文本。

    Args:
        text: 正文。
        message_id: 消息 id。
        state: 消息状态。

    Returns:
        入站消息。
    """
    return ILinkMessage(message_id, "wx-user", "bot-1", "", "ctx", text, 1, state)


def _snapshot(run_id: UUID, status: str, content: str) -> RunSnapshot:
    """构造运行快照。

    Args:
        run_id: 运行标识。
        status: 运行状态。
        content: 助手正文。

    Returns:
        快照。
    """
    now = datetime.now(UTC)
    return RunSnapshot(
        run=RunView(
            id=run_id,
            conversation_id=uuid4(),
            status=status,  # type: ignore[arg-type]
            model="test",
            input_sequence=1,
            error_code=None,
            error_message=None,
            cancel_requested_at=None,
            started_at=now,
            finished_at=None if status in {"pending", "running"} else now,
            created_at=now,
        ),
        message=MessageView(
            id=uuid4(),
            conversation_id=uuid4(),
            run_id=run_id,
            sequence=2,
            role="assistant",
            content=content,
            status="completed",
            created_at=now,
            updated_at=now,
        ),
    )


def _handler(
    store: MemoryStore, ilink: FakeILink, *, allowed: bool = True, approvals: FakeApprovals | None = None
) -> tuple[InboundHandler, FakeChat]:
    """组装入站处理器。

    Args:
        store: 内存存储。
        ilink: 假的 iLink。
        allowed: 空间成员检查是否通过。
        approvals: 审批替身。

    Returns:
        处理器和聊天替身。
    """
    chat = FakeChat()
    handler = InboundHandler(
        _settings(),
        store,  # type: ignore[arg-type]
        ilink,  # type: ignore[arg-type]
        chat,
        FakeAgents(),
        FakeMembers(found=True, allowed=allowed),
        approvals or FakeApprovals(),
    )
    return handler, chat


@pytest.mark.asyncio
async def test_qr_bind_confirm_stores_encrypted_token() -> None:
    """扫码确认后只保存密文，接口响应里没有 bot_token。"""
    settings = _settings()
    crypto = ChannelCrypto(settings)
    store = MemoryStore(crypto)
    ilink = FakeILink()
    ilink.qr_status = QrStatus(
        status="confirmed",
        bot_token="plain-token",
        ilink_bot_id="bot-1",
        baseurl="https://ilinkai.weixin.qq.com",
        ilink_user_id="wx-user",
    )
    service = ChannelService(store, ilink, crypto, settings)  # type: ignore[arg-type]
    scope = ResourceScope(uuid4(), uuid4())
    started = await service.start_bind(scope)
    confirmed = await service.poll_bind(scope, started.session_id)
    assert confirmed.status == "confirmed"
    assert confirmed.ilink_user_id == "wx-user"
    assert "plain-token" not in confirmed.model_dump().values()
    assert confirmed.account_id is not None
    assert store.ciphertext[confirmed.account_id] != "plain-token"
    assert crypto.decrypt(store.ciphertext[confirmed.account_id]) == "plain-token"


@pytest.mark.asyncio
async def test_duplicate_and_streaming_partial_do_not_run_twice() -> None:
    """相同 message_id 只跑一次；未完成记录允许完成态覆盖。"""
    store = MemoryStore(ChannelCrypto(_settings()))
    ilink = FakeILink()
    handler, chat = _handler(store, ilink)
    account = _account()
    partial = _message("你好", state=1)
    final = _message("你好", state=2)
    await handler.handle(account, partial)
    await handler.handle(account, final)
    await handler.handle(account, final)
    await handler.drain()
    assert chat.runs == 1
    assert ilink.sent == ["模型回复"]


@pytest.mark.asyncio
async def test_partial_survives_handler_restart_and_late_final_runs_once() -> None:
    """只有增量时不执行指令，重启后可提醒，迟到完成态仍处理一次。"""
    store = MemoryStore(ChannelCrypto(_settings()))
    ilink = FakeILink()
    handler, chat = _handler(store, ilink)
    account = _account()
    await handler.handle(account, _message("同意", state=1))
    assert chat.runs == 0
    assert store.inbound_reasons[(account.id, "100")] == "partial_wait"
    restarted, recovered_chat = _handler(store, ilink)
    await restarted.remind_incomplete(account)
    await restarted.remind_incomplete(account)
    assert ilink.sent == [PARTIAL_NOTICE]
    await restarted.handle(account, _message("同意后先解释这项操作", state=2))
    await restarted.handle(account, _message("同意后先解释这项操作", state=2))
    await restarted.drain()
    assert recovered_chat.runs == 1
    assert store.inbound_reasons[(account.id, "100")] is None


@pytest.mark.asyncio
async def test_partial_notice_failure_remains_retryable() -> None:
    """提醒发送失败时保留待提醒状态，不假记为送达。"""
    store = MemoryStore(ChannelCrypto(_settings()))
    ilink = FakeILink()
    handler, _chat = _handler(store, ilink)
    account = _account()
    await handler.handle(account, _message("待补全", state=1))
    handler.send_text = AsyncMock(return_value=False)  # type: ignore[method-assign]
    await handler.remind_incomplete(account)
    assert store.inbound_reasons[(account.id, "100")] == "partial_wait"


@pytest.mark.asyncio
async def test_dispatch_failure_after_dedupe_is_replayed() -> None:
    """写入去重记录之后的数据库异常不会使重投被吞掉。"""
    store = MemoryStore(ChannelCrypto(_settings()))
    ilink = FakeILink()
    handler, chat = _handler(store, ilink)
    account = _account()
    touch = store.touch_inbound
    store.touch_inbound = AsyncMock(side_effect=RuntimeError("private database error"))  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        await handler.handle(account, _message("请调整任务"))
    assert store.inbound_reasons[(account.id, "100")] == "handling"
    store.touch_inbound = touch  # type: ignore[method-assign]
    await handler.handle(account, _message("请调整任务"))
    await handler.drain()
    assert chat.runs == 1


@pytest.mark.asyncio
async def test_other_channels_keep_atomic_dedupe_during_dispatch() -> None:
    """其他平台并发重投时，不能把正在派发的同一事件再次放行。"""
    store = MemoryStore(ChannelCrypto(_settings()))
    handler, _chat = _handler(store, FakeILink())
    account = _account()
    account.channel_type = "feishu"
    entered, release = asyncio.Event(), asyncio.Event()

    async def dispatch(current: AccountRecord, message: ILinkMessage) -> None:
        """挂起首个派发，覆盖同一事件在处理期间重投的窗口。"""
        del current, message
        entered.set()
        await release.wait()

    handler._dispatch = AsyncMock(side_effect=dispatch)  # type: ignore[method-assign]
    first = asyncio.create_task(handler.handle(account, _message("重复事件")))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        await asyncio.wait_for(handler.handle(account, _message("重复事件")), 2)
        assert handler._dispatch.await_count == 1
    finally:
        release.set()
        await first


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["pending", "running", "completed", "failed"])
async def test_replay_attaches_to_existing_run(status: str) -> None:
    """已创建的运行在重投后继续投递，pending 之外的状态也不会被直接忽略。"""
    store = MemoryStore(ChannelCrypto(_settings()))
    ilink = FakeILink()
    handler, chat = _handler(store, ilink)
    account = _account()
    run_id = uuid4()
    chat.create_run = AsyncMock(return_value=_snapshot(run_id, status, ""))  # type: ignore[method-assign]
    await handler.handle(account, _message("原来的问题"))
    await handler.drain()
    assert ilink.sent == ["模型回复"]


@pytest.mark.asyncio
async def test_schedule_failure_does_not_poison_run_dedupe() -> None:
    """运行已创建但调度失败后，重投仍能调度同一运行并回复。"""
    store = MemoryStore(ChannelCrypto(_settings()))
    ilink = FakeILink()
    handler, chat = _handler(store, ilink)
    account = _account()
    run_id = uuid4()
    chat.create_run = AsyncMock(return_value=_snapshot(run_id, "pending", ""))  # type: ignore[method-assign]
    chat.schedule = MagicMock(side_effect=[RuntimeError("schedule failed"), None])  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        await handler.handle(account, _message("请执行"))
    assert run_id not in handler.direct_runs
    await handler.handle(account, _message("请执行"))
    await handler.drain()
    assert chat.schedule.call_count == 2
    assert ilink.sent == ["模型回复"]


@pytest.mark.asyncio
async def test_partial_without_message_id_uses_stable_client_identity() -> None:
    """无 message_id 时跨状态改变正文，仍按 client_id 关联到同一入站。"""
    from dataclasses import replace

    store = MemoryStore(ChannelCrypto(_settings()))
    ilink = FakeILink()
    handler, chat = _handler(store, ilink)
    account = _account()
    partial = replace(_message("部", "", 1), client_id="stable-client")
    final = replace(partial, text="完整内容", message_state=2, context_token="new-token")
    await handler.handle(account, partial)
    await handler.handle(account, final)
    await handler.handle(account, final)
    await handler.drain()
    assert chat.runs == 1
    assert len(store.seen) == 1
    assert set(store.inbound_reasons.values()) == {None}


@pytest.mark.asyncio
async def test_session_expired_pauses_polling_for_about_an_hour() -> None:
    """getUpdates 返回 -14 时暂停约一小时，暂停期内不再请求。"""
    settings = _settings()
    crypto = ChannelCrypto(settings)
    store = MemoryStore(crypto)
    account = _account()
    store.accounts[account.id] = account
    ilink = FakeILink()
    ilink.page = UpdatesPage([], "", True, None)
    runtime = ChannelRuntime(
        MagicMock(),
        settings,
        crypto,
        ilink,  # type: ignore[arg-type]
        store,  # type: ignore[arg-type]
        MagicMock(),
        MagicMock(),
        MagicMock(),
    )
    await runtime.poll_once(account)
    assert account.paused_until is not None
    assert account.paused_until - datetime.now(UTC) > timedelta(seconds=3500)
    await runtime.poll_once(account)
    assert ilink.calls == 1


@pytest.mark.asyncio
async def test_proactive_push_respects_24h_window() -> None:
    """超过 24 小时不发送，只记录 outside_window；窗口内才发送。"""
    store = MemoryStore(ChannelCrypto(_settings()))
    ilink = FakeILink()
    handler, _chat = _handler(store, ilink)
    account = _account()
    stale = datetime.now(UTC) - timedelta(hours=25)
    fresh = datetime.now(UTC) - timedelta(hours=1)
    store.peers[(account.id, account.workspace_id, "wx-user")] = PeerLink(
        account.id, account.workspace_id, "wx-user", uuid4(), "ctx", stale
    )
    first = uuid4()
    await handler.push_proactive(account, "【定时问答】\n结果", run_id=first)
    assert ilink.sent == []
    assert store.outbounds[-1][0] == "skipped"
    assert store.outbounds[-1][1] == "outside_window"
    store.peers[(account.id, account.workspace_id, "wx-user")] = PeerLink(
        account.id, account.workspace_id, "wx-user", uuid4(), "ctx", fresh
    )
    await handler.push_proactive(account, "【定时问答】\n结果", run_id=uuid4())
    assert ilink.sent == ["【定时问答】\n结果"]


@pytest.mark.asyncio
async def test_approval_reply_uses_existing_decide() -> None:
    """同意和拒绝短码会带着原因调用审批服务。"""
    store = MemoryStore(ChannelCrypto(_settings()))
    ilink = FakeILink()
    approvals = FakeApprovals()
    handler, _chat = _handler(store, ilink, approvals=approvals)
    account = _account()
    store.codes[(account.id, "AB23")] = ApprovalTicket("AB23", account.id, uuid4(), uuid4(), account.workspace_id)
    store.codes[(account.id, "CD34")] = ApprovalTicket("CD34", account.id, uuid4(), uuid4(), account.workspace_id)
    await handler.handle(account, _message("同意 AB23", "m1"))
    await handler.handle(account, _message("拒绝 CD34 预算不够", "m2"))
    assert approvals.calls == [("approve", None), ("reject", "预算不够")]
    assert "已同意。" in ilink.sent
    assert "已拒绝。" in ilink.sent


@pytest.mark.asyncio
async def test_unauthorized_workspace_switch_does_not_change_binding() -> None:
    """不是目标空间成员时保持原空间，并说明原因。"""
    store = MemoryStore(ChannelCrypto(_settings()))
    ilink = FakeILink()
    handler, _chat = _handler(store, ilink, allowed=False)
    account = _account()
    original = account.workspace_id
    await handler.handle(account, _message("/ws other-space", "m-ws"))
    assert account.workspace_id == original
    assert store.workspaces == []
    assert any("不是该空间的成员" in item for item in ilink.sent)


@pytest.mark.asyncio
async def test_commands_new_agent_and_missing_approval_code() -> None:
    """新对话、Agent 列表和无效确认码都只回复说明，不创建问答运行。"""
    store = MemoryStore(ChannelCrypto(_settings()))
    ilink = FakeILink()
    handler, chat = _handler(store, ilink)
    account = _account()
    await handler.handle(account, _message("/new", "n1"))
    await handler.handle(account, _message("/agent", "n2"))
    await handler.handle(account, _message("同意 ZZ99", "n3"))
    await handler.handle(account, _message("", "n4"))
    assert chat.runs == 0
    assert "已开始新对话。" in ilink.sent
    assert any("序列助手" in item for item in ilink.sent)
    assert any("没有找到这个确认码" in item for item in ilink.sent)
    assert any("只能处理文字" in item for item in ilink.sent)


@pytest.mark.asyncio
async def test_schedule_result_and_approval_push_use_the_window() -> None:
    """定时结果在窗口内推送；审批在窗口外只记原因。"""
    settings = _settings()
    crypto = ChannelCrypto(settings)
    store = MemoryStore(crypto)
    ilink = FakeILink()
    handler, _chat = _handler(store, ilink)
    account = _account()
    store.accounts[account.id] = account
    runtime = ChannelRuntime(
        MagicMock(),
        settings,
        crypto,
        ilink,  # type: ignore[arg-type]
        store,  # type: ignore[arg-type]
        MagicMock(),
        MagicMock(),
        MagicMock(),
    )
    runtime.handler = handler
    stale_run = uuid4()
    fresh_run = uuid4()
    muted_run = uuid4()
    conversation_id = uuid4()
    long_body = "晨报正文\n\n" + "今日动态。" * settings.ilink_message_chunk_characters + "\n\n末项。"
    expected_delivery = f"【定时问答 · 每日晨报】\n{long_body}"
    store.deliveries[stale_run] = RunDelivery(
        stale_run,
        account.user_id,
        account.workspace_id,
        conversation_id,
        "completed",
        "晨报正文",
        None,
        "schedule_abc",
        uuid4(),
        "每日晨报",
        True,
    )
    store.deliveries[fresh_run] = RunDelivery(
        fresh_run,
        account.user_id,
        account.workspace_id,
        conversation_id,
        "completed",
        f"## {long_body}",
        None,
        "schedule_abc",
        uuid4(),
        "每日晨报",
        True,
    )
    store.deliveries[muted_run] = RunDelivery(
        muted_run,
        account.user_id,
        account.workspace_id,
        conversation_id,
        "completed",
        "不应推送",
        None,
        "schedule_abc",
        uuid4(),
        "静默任务",
        False,
    )
    store.peers[(account.id, account.workspace_id, "wx-user")] = PeerLink(
        account.id, account.workspace_id, "wx-user", uuid4(), "ctx", datetime.now(UTC) - timedelta(hours=30)
    )
    await runtime.on_run_finished(stale_run)
    assert ilink.sent == []
    assert store.outbounds[-1][1] == "outside_window"
    store.peers[(account.id, account.workspace_id, "wx-user")] = PeerLink(
        account.id, account.workspace_id, "wx-user", uuid4(), "ctx", datetime.now(UTC) - timedelta(minutes=5)
    )
    await runtime.on_run_finished(fresh_run)
    assert len(ilink.sent) > 1
    assert all(len(part) <= settings.ilink_message_chunk_characters for part in ilink.sent)
    assert "".join(ilink.sent) == expected_delivery
    sent = ilink.sent.copy()
    linked = store.peers[(account.id, account.workspace_id, "wx-user")]
    assert linked.conversation_id == conversation_id
    await runtime.on_run_finished(muted_run)
    assert ilink.sent == sent
    # 即使用户已绑定微信且窗口有效，网页问答也不应跨通道发送。
    for status in ("completed", "failed"):
        web_run = uuid4()
        store.deliveries[web_run] = RunDelivery(
            web_run,
            account.user_id,
            account.workspace_id,
            conversation_id,
            status,
            "网页回答",
            "网页错误",
            "web_question",
            None,
            None,
            False,
        )
        await runtime.on_run_finished(web_run)
        assert ilink.sent == sent
    handler.direct_runs.add(fresh_run)
    await runtime.on_run_finished(fresh_run)
    assert ilink.sent == sent
    store.peers[(account.id, account.workspace_id, "wx-user")] = PeerLink(
        account.id, account.workspace_id, "wx-user", uuid4(), "ctx", datetime.now(UTC) - timedelta(hours=30)
    )
    notice = ApprovalNotice(
        uuid4(), uuid4(), account.workspace_id, account.user_id, "创建定时任务", "{}", datetime.now(UTC)
    )
    await runtime.on_approval(notice)
    assert "同意" not in "".join(ilink.sent)
    assert store.outbounds[-1][1] == "outside_window"


@pytest.mark.asyncio
async def test_bind_status_edges_and_unbind() -> None:
    """未配置密钥、需要数字验证码、过期换码和解绑。"""
    empty = _settings(channel_token_key=SecretStr(""))
    disabled = ChannelService(MemoryStore(ChannelCrypto(empty)), FakeILink(), ChannelCrypto(empty), empty)  # type: ignore[arg-type]
    with pytest.raises(ApplicationError) as caught:
        await disabled.list_accounts(ResourceScope(uuid4(), uuid4()))
    assert caught.value.code == "CHANNEL_NOT_CONFIGURED"

    settings = _settings()
    crypto = ChannelCrypto(settings)
    store = MemoryStore(crypto)
    ilink = FakeILink()
    service = ChannelService(store, ilink, crypto, settings)  # type: ignore[arg-type]
    scope = ResourceScope(uuid4(), uuid4())
    ilink.qr_status = QrStatus("need_verifycode")
    started = await service.start_bind(scope)
    waiting = await service.poll_bind(scope, started.session_id)
    assert "数字" in waiting.message
    ilink.qr_status = QrStatus("expired")
    refreshed = await service.poll_bind(scope, started.session_id)
    assert refreshed.status == "pending"
    assert refreshed.qrcode_img_content.startswith("https://")
    account = _account(scope.user_id)
    account.workspace_id = scope.workspace_id
    store.accounts[account.id] = account
    listed = await service.list_accounts(scope)
    assert listed[0].id == account.id
    assert not hasattr(listed[0], "token")
    await service.unbind(scope, account.id)
    assert store.accounts[account.id].status == "unbound"


def test_missing_token_waits_a_minute() -> None:
    """解不开凭证时按分钟重试，避免空转打数据库。"""
    account = _account()
    account.token = ""
    assert poll_wait_seconds(account, datetime.now(UTC)) == TOKEN_RETRY_SECONDS


@pytest.mark.asyncio
async def test_pause_status_returns_to_active_after_the_hour() -> None:
    """暂停时间一过，设置页看到的状态回到已连接。"""
    settings = _settings()
    store = MemoryStore(ChannelCrypto(settings))
    ilink = FakeILink()
    ilink.page = UpdatesPage([], "cursor-next", False, None)
    account = _account()
    account.status = "paused"
    account.paused_until = datetime.now(UTC) - timedelta(seconds=5)
    store.accounts[account.id] = account
    runtime = ChannelRuntime(
        MagicMock(),
        settings,
        ChannelCrypto(settings),
        ilink,  # type: ignore[arg-type]
        store,  # type: ignore[arg-type]
        MagicMock(),
        MagicMock(),
        MagicMock(),
    )
    await runtime.poll_once(account)
    assert account.status == "active"
    assert account.paused_until is None
    assert account.updates_cursor == "cursor-next"


@pytest.mark.asyncio
async def test_cursor_advances_only_after_the_batch_is_handled() -> None:
    """处理中途失败时不推进游标，下一次长轮询还能看到这批消息。"""
    settings = _settings()
    store = MemoryStore(ChannelCrypto(settings))
    ilink = FakeILink()
    ilink.page = UpdatesPage([_message("你好", "42")], "cursor-next", False, None)
    account = _account()
    store.accounts[account.id] = account
    runtime = ChannelRuntime(
        MagicMock(),
        settings,
        ChannelCrypto(settings),
        ilink,  # type: ignore[arg-type]
        store,  # type: ignore[arg-type]
        MagicMock(),
        MagicMock(),
        MagicMock(),
    )

    async def fail(current: AccountRecord, message: ILinkMessage) -> None:
        del current, message
        raise RuntimeError("处理失败")

    runtime.handler.handle = fail  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        await runtime.poll_once(account)
    assert account.updates_cursor == ""
    assert ilink.calls == 1


@pytest.mark.asyncio
async def test_messages_without_id_dedupe_replays_but_not_distinct_text() -> None:
    """没有 message_id 时，不同文本各开一次运行；同一条重放不再开。"""
    store = MemoryStore(ChannelCrypto(_settings()))
    ilink = FakeILink()
    handler, chat = _handler(store, ilink)
    account = _account()
    first = _message("第一条", "")
    await handler.handle(account, first)
    await handler.handle(account, _message("第二条", ""))
    await handler.handle(account, first)
    await handler.drain()
    assert chat.runs == 2


@pytest.mark.asyncio
async def test_welcome_help_and_window_reminder() -> None:
    """第一次发消息先看到说明；窗口只提醒一次。"""
    store = MemoryStore(ChannelCrypto(_settings()))
    ilink = FakeILink()
    handler, chat = _handler(store, ilink)
    account = _account()
    account.welcome_pending = True
    store.accounts[account.id] = account
    await handler.handle(account, _message("你好", "hi"))
    await handler.drain()
    assert ilink.sent[0].startswith("已绑定微信")
    assert chat.runs == 1
    assert account.welcome_pending is False
    await handler.handle(account, _message("/help", "help"))
    assert ilink.sent[-1].startswith("已绑定微信")
    inbound = datetime.now(UTC) - timedelta(hours=23)
    store.peers[(account.id, account.workspace_id, "wx-user")] = PeerLink(
        account.id, account.workspace_id, "wx-user", uuid4(), "ctx", inbound
    )
    await handler.remind_if_due(account)
    await handler.remind_if_due(account)
    assert ilink.sent.count("回复任意内容可继续接收推送") == 1


@pytest.mark.asyncio
async def test_bare_approval_one_many_and_web_only() -> None:
    """一项写操作可以只回复同意；多项要确认码；删除只能在网页处理。"""
    store = MemoryStore(ChannelCrypto(_settings()))
    ilink = FakeILink()
    approvals = FakeApprovals()
    handler, _chat = _handler(store, ilink, approvals=approvals)
    account = _account()
    store.codes[(account.id, "AB23")] = ApprovalTicket(
        "AB23", account.id, uuid4(), uuid4(), account.workspace_id, "write", "创建定时任务"
    )
    store.codes[(account.id, "CD34")] = ApprovalTicket(
        "CD34", account.id, uuid4(), uuid4(), account.workspace_id, "write", "另一项"
    )
    await handler.handle(account, _message("1", "a2"))
    assert approvals.calls == []
    assert any("多项" in item for item in ilink.sent)
    store.codes.pop((account.id, "CD34"))
    await handler.handle(account, _message("同意", "a1"))
    assert approvals.calls == [("approve", None)]
    store.codes.clear()
    store.codes[(account.id, "EF56")] = ApprovalTicket(
        "EF56", account.id, uuid4(), uuid4(), account.workspace_id, "delete", "删除文档"
    )
    await handler.handle(account, _message("同意", "a3"))
    assert len(approvals.calls) == 1
    assert any("只能在网页确认" in item for item in ilink.sent)


@pytest.mark.asyncio
async def test_wechat_sends_only_the_entire_long_answer() -> None:
    """长答按消息上限完整投递，正文中的链接和最后一项都会送出。"""
    settings = _settings(
        channel_progress_after_seconds=0.01,
        channel_progress_interval_seconds=0.05,
        channel_reply_preview_characters=80,
        ilink_message_chunk_characters=160,
    )
    store = MemoryStore(ChannelCrypto(settings))
    ilink = FakeILink()
    chat = FakeChat()
    calls = {"n": 0}
    url = "https://example.test/reports/latest"
    expected = "标题\n\n重点\n\n" + "甲" * 286 + f"\n\n报告（{url}）\n\n最后一项🚩。"

    async def snapshot(run_id: UUID) -> RunSnapshot:
        calls["n"] += 1
        if calls["n"] < 3:
            await asyncio.sleep(0.02)
            return _snapshot(run_id, "running", "")
        body = "嗯。\n正在输入…\n# 标题\n\n**重点**\n\n" + "甲" * 286 + f"\n\n[报告]({url})\n\n最后一项🚩。"
        return _snapshot(run_id, "completed", body)

    async def activity(run_id: UUID) -> str:
        del run_id
        return "正在查知识库…"

    chat.snapshot = snapshot  # type: ignore[method-assign]
    chat.activity = activity  # type: ignore[method-assign]
    handler = InboundHandler(
        settings,
        store,  # type: ignore[arg-type]
        ilink,  # type: ignore[arg-type]
        chat,
        FakeAgents(),
        FakeMembers(found=True, allowed=True),
        FakeApprovals(),
    )
    account = _account()
    await handler.handle(account, _message("总结一下", "long"))
    await handler.drain()
    assert not ilink.typing
    parts = ilink.sent
    assert len(parts) > 1
    assert all(0 < len(part) <= settings.ilink_message_chunk_characters for part in parts)
    assert "".join(parts) == expected
    assert any(url in part for part in parts)
    assert store.outbounds[-1][0] == "sent"


@pytest.mark.asyncio
async def test_binding_list_shows_window_and_skipped_push() -> None:
    """网页能看到窗口何时关闭，以及没推送出去的原因。"""
    settings = _settings()
    crypto = ChannelCrypto(settings)
    store = MemoryStore(crypto)
    service = ChannelService(store, FakeILink(), crypto, settings)  # type: ignore[arg-type]
    scope = ResourceScope(uuid4(), uuid4())
    account = _account(scope.user_id)
    store.accounts[account.id] = account
    inbound = datetime.now(UTC) - timedelta(hours=1)
    store.peers[(account.id, account.workspace_id, "wx-user")] = PeerLink(
        account.id, account.workspace_id, "wx-user", None, "ctx", inbound
    )
    await store.log_outbound(account.id, "wx-user", "skipped", "outside_window", None, "晨报正文")
    listed = await service.list_accounts(scope)
    assert listed[0].window_open is True
    assert listed[0].window_note.startswith("推送可用至")
    assert listed[0].skipped_pushes[0].reason == "outside_window"
    assert listed[0].skipped_pushes[0].excerpt == "晨报正文"


@pytest.mark.asyncio
async def test_failed_welcome_and_reminder_can_retry() -> None:
    """发送失败时不把欢迎语和窗口提醒标成已完成。"""
    store = MemoryStore(ChannelCrypto(_settings()))
    ilink = FakeILink()
    ilink.fail_sends = 1
    handler, _chat = _handler(store, ilink)
    account = _account()
    account.welcome_pending = True
    store.accounts[account.id] = account
    await handler.handle(account, _message("你好", "hi-fail"))
    await handler.drain()
    assert account.welcome_pending is True
    ilink.fail_sends = 0
    await handler.handle(account, _message("再试一次", "hi-ok"))
    await handler.drain()
    assert account.welcome_pending is False
    assert any(item.startswith("已绑定微信") for item in ilink.sent)
    inbound = datetime.now(UTC) - timedelta(hours=23)
    store.peers[(account.id, account.workspace_id, "wx-user")] = PeerLink(
        account.id, account.workspace_id, "wx-user", uuid4(), "ctx", inbound
    )
    ilink.fail_sends = 1
    await handler.remind_if_due(account)
    peer = store.peers[(account.id, account.workspace_id, "wx-user")]
    assert peer.reminder_for_inbound_at is None
    await handler.remind_if_due(account)
    peer = store.peers[(account.id, account.workspace_id, "wx-user")]
    assert peer.reminder_for_inbound_at == inbound


@pytest.mark.asyncio
async def test_invalid_reject_code_does_not_reject_the_only_pending_item() -> None:
    """拒绝后面带了不合规代号时，不要当成不带码的拒绝。"""
    store = MemoryStore(ChannelCrypto(_settings()))
    ilink = FakeILink()
    approvals = FakeApprovals()
    handler, _chat = _handler(store, ilink, approvals=approvals)
    account = _account()
    store.codes[(account.id, "AB23")] = ApprovalTicket(
        "AB23", account.id, uuid4(), uuid4(), account.workspace_id, "write", "创建定时任务"
    )
    await handler.handle(account, _message("拒绝 AB12", "bad-code"))
    assert approvals.calls == []
    assert any("没有找到这个确认码" in item for item in ilink.sent)


@pytest.mark.asyncio
async def test_wechat_busy_retries_without_progress() -> None:
    """第二个问题短暂遇到会话锁时，静默重试且只回正文。"""
    settings = _settings()
    store = MemoryStore(ChannelCrypto(settings))
    ilink = FakeILink()
    chat = FakeChat()
    original = chat.create_run
    attempts: list[str] = []

    async def create(scope: ResourceScope, conversation_id: UUID, content: str, idempotency_key: str) -> RunSnapshot:
        """模拟上一问尚未结束。"""
        attempts.append(idempotency_key)
        if len(attempts) == 1:
            raise ApplicationError("RUN_IN_PROGRESS", "运行中", 409)
        return await original(scope, conversation_id, content, idempotency_key)

    chat.create_run = create  # type: ignore[method-assign]
    handler = InboundHandler(
        settings, store, ilink, chat, FakeAgents(),  # type: ignore[arg-type]
        FakeMembers(found=True, allowed=True), FakeApprovals(),
    )
    await handler.handle(_account(), _message("第二问", "busy"))
    await handler.drain()
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert ilink.sent == ["模型回复"]
    assert not ilink.typing


@pytest.mark.asyncio
async def test_wechat_followup_waits_for_delivery() -> None:
    """前一条未发送完毕时，后续提问保留顺序。"""
    settings = _settings()
    store = MemoryStore(ChannelCrypto(settings))
    ilink = FakeILink()
    chat = FakeChat()
    account = _account()
    handler = InboundHandler(
        settings, store, ilink, chat, FakeAgents(),  # type: ignore[arg-type]
        FakeMembers(found=True, allowed=True), FakeApprovals(),
    )
    await handler.handle(account, _message("第一问", "one"))
    await handler.handle(account, _message("第二问", "two"))
    await handler.handle(account, _message("第三问", "three"))
    assert chat.runs == 1
    await handler.drain()
    assert chat.runs == 3
    assert ilink.sent == ["模型回复"] * 3
    assert not ilink.typing
