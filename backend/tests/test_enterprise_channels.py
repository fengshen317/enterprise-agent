"""企业渠道：能力标记、官方请求形状、绑定码和微信窗口回归。"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from app.api.auth import get_identity, get_scope
from app.channels.capabilities import (
    bind_instructions,
    capability_for,
    delivery_skip_reason,
    reminder_due,
    welcome_text,
)
from app.channels.commands import parse_inbound
from app.channels.dingtalk import TOPIC, DingTalkClient, _handle_frame, classify_dingtalk_send, parse_dingtalk_message
from app.channels.enterprise import EnterpriseChannelService
from app.channels.feishu import FeishuClient, parse_feishu_card, parse_feishu_event
from app.channels.handler import InboundHandler
from app.channels.qq_bot import QQBotClient, api_base, parse_qq_dispatch
from app.channels.records import AccountRecord, AppRecord, PeerLink
from app.channels.send_error import ChannelSendError
from app.core.config import Settings
from app.core.errors import ApplicationError
from app.schemas.auth import AuthContext, ResourceScope
from app.services.push_channels import apply_wechat_flag, normalize_push_channels


async def test_enterprise_config_routes_require_system_admin(
    app: FastAPI, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """有效空间不会给普通会话部署级写入权限。"""
    user_id, workspace_id = uuid4(), uuid4()
    first_admin = False

    async def identity() -> AuthContext:
        return AuthContext(user_id, uuid4(), "robot-admin", "用户", datetime.now(UTC), first_admin=first_admin)

    async def scope() -> ResourceScope:
        return ResourceScope(user_id, workspace_id)

    app.dependency_overrides[get_identity] = identity
    app.dependency_overrides[get_scope] = scope
    service = app.state.enterprise_channels
    save = AsyncMock(
        return_value={
            "channel_type": "dingtalk",
            "external_app_id": "robot",
            "status": "active",
            "secret_configured": True,
        }
    )
    disable = AsyncMock()
    monkeypatch.setattr(service, "save_app", save)
    monkeypatch.setattr(service, "disable_app", disable)
    payload = {"channel_type": "dingtalk", "external_app_id": "robot"}
    assert (await client.post("/api/channels/apps", json=payload)).status_code == 403
    assert (await client.post("/api/channels/apps/dingtalk/disable")).status_code == 403
    save.assert_not_awaited()
    disable.assert_not_awaited()
    first_admin = True
    assert (await client.post("/api/channels/apps", json=payload)).status_code == 200
    assert (await client.post("/api/channels/apps/dingtalk/disable")).status_code == 204
    save.assert_awaited_once()
    disable.assert_awaited_once_with("dingtalk")


async def test_qq_onboarding_requires_admin_and_current_session(
    app: FastAPI, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """扫码只接入部署级机器人，授权只能由发起会话确认一次。"""
    from collections.abc import Callable

    from qqbot_agent_sdk.onboard import OnboardResult

    from app.channels import qq_onboarding
    from app.channels.enterprise import ChannelAppInput, ChannelAppView

    scope = ResourceScope(uuid4(), uuid4())
    owner_session_id, other_session_id = uuid4(), uuid4()
    session_id = owner_session_id
    is_admin = False
    qr_url = "https://q.qq.com/qqbot/openclaw/connect.html?task_id=test"
    secret = "fake-qq-secret"
    baseline = ChannelAppView(channel_type="qq", external_app_id="", status="disabled", secret_configured=False)
    authorized = ChannelAppView(
        channel_type="qq", external_app_id="qq-test", status="active", secret_configured=True, sandbox=True,
    )

    async def identity() -> AuthContext:
        """按测试步骤模拟系统管理员及其不同登录会话。"""
        return AuthContext(scope.user_id, session_id, "qq-admin", "管理员", datetime.now(UTC), first_admin=is_admin)

    async def get_test_scope() -> ResourceScope:
        """固定管理员保存时所在的工作空间。"""
        return scope

    async def authorize(on_qr_ready: Callable[[str], None], poll_timeout: float) -> OnboardResult:
        """模拟腾讯成功发放凭证，密钥只交给后端。"""
        assert poll_timeout > 0
        on_qr_ready(qr_url)
        return OnboardResult(app_id="qq-test", client_secret=secret, user_openid="scan-user")

    app.dependency_overrides[get_identity] = identity
    app.dependency_overrides[get_scope] = get_test_scope
    monkeypatch.setattr(qq_onboarding, "start_onboard", authorize)
    monkeypatch.setattr(app.state.enterprise_channels, "qq_app", AsyncMock(return_value=baseline))
    save = AsyncMock(return_value=authorized)
    monkeypatch.setattr(app.state.enterprise_channels, "save_scanned_qq", save)

    entry = "/api/channels/qq/onboarding"
    assert (await client.post(entry)).status_code == 403
    is_admin = True
    started = await client.post(entry)
    assert started.status_code == 201
    assert started.headers["cache-control"] == "no-store"
    path = f"{entry}/{started.json()['id']}"

    is_admin = False
    assert (await client.get(path)).status_code == 403
    assert (await client.post(f"{path}/confirm", json={})).status_code == 403
    assert (await client.delete(path)).status_code == 403
    is_admin = True
    session_id = other_session_id
    assert (await client.get(path)).status_code == 404
    assert (await client.post(f"{path}/confirm", json={})).status_code == 404
    assert (await client.delete(path)).status_code == 404
    save.assert_not_awaited()

    session_id = owner_session_id
    result = await client.get(path)
    assert result.json()["status"] == "authorized"
    assert result.json()["app_id"] == "qq-test"
    assert result.json()["qr_url"] == ""
    assert secret not in started.text and secret not in result.text
    response = await client.post(f"{path}/confirm", json={"sandbox": True})
    assert response.status_code == 200 and secret not in response.text
    save.assert_awaited_once_with(
        scope, ChannelAppInput(channel_type="qq", external_app_id="qq-test", secret=secret, sandbox=True), baseline,
    )
    assert (await client.post(f"{path}/confirm", json={})).status_code == 404


async def test_feishu_task_exits_when_sdk_thread_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """SDK 失败后释放监督任务，下一轮可以建立新的连接。"""
    import lark_oapi.ws

    sdk_calls: list[lark_oapi.ws.Client] = []

    def start(sdk: lark_oapi.ws.Client) -> None:
        sdk_calls.append(sdk)
        if len(sdk_calls) == 1:
            raise RuntimeError("SDK exited")

    monkeypatch.setattr(lark_oapi.ws.Client, "start", start)
    app = AppRecord(uuid4(), None, "feishu", "app-id", "active")
    client = FeishuClient()
    try:
        for _ in range(2):
            await asyncio.wait_for(client.serve(app, AsyncMock()), timeout=2)
    finally:
        await client.aclose()
    assert len(sdk_calls) == 2 and sdk_calls[0] is not sdk_calls[1]


async def test_dingtalk_ack_follows_successful_dispatch() -> None:
    """处理失败时不给成功确认，控制帧仍独立应答。"""
    socket = AsyncMock()
    frame = json.dumps({"type": "CALLBACK", "headers": {"topic": TOPIC, "messageId": "m1"}, "data": {"msgId": "m1"}})

    async def receive(_event: object) -> None:
        socket.send.assert_not_awaited()

    with pytest.raises(RuntimeError, match="store unavailable"):
        await _handle_frame(socket, frame, AsyncMock(side_effect=RuntimeError("store unavailable")))
    socket.send.assert_not_awaited()
    await _handle_frame(socket, frame, receive)
    assert json.loads(socket.send.await_args.args[0])["headers"]["messageId"] == "m1"
    ping = json.dumps({"type": "SYSTEM", "headers": {"topic": "ping", "messageId": "p1"}, "data": '{"opaque":"x"}'})
    await _handle_frame(socket, ping, AsyncMock())
    assert json.loads(socket.send.await_args.args[0])["data"] == '{"opaque":"x"}'


def test_window_policy_follows_each_platform() -> None:
    """飞书不套用 24 小时文案；QQ 被动窗口是 60 分钟；钉钉主动推送要求先有单聊。"""
    settings = _settings()
    now = datetime.now(UTC)
    fresh = PeerLink(uuid4(), uuid4(), "peer", None, "ctx", now - timedelta(minutes=10))
    stale = PeerLink(uuid4(), uuid4(), "peer", None, "ctx", now - timedelta(hours=25))
    assert delivery_skip_reason(capability_for("ilink"), stale, now, settings) == "outside_window"
    assert delivery_skip_reason(capability_for("feishu"), None, now, settings) is None
    assert "超过 24 小时没有发消息" not in welcome_text("feishu")
    assert "没有 24 小时回复窗口" in welcome_text("feishu")
    assert "可用范围" in welcome_text("feishu")
    assert delivery_skip_reason(capability_for("dingtalk"), None, now, settings) == "no_prior_chat"
    assert delivery_skip_reason(capability_for("dingtalk"), fresh, now, settings) is None
    qq = capability_for("qq")
    assert qq.window_hours == 1
    assert qq.window_reply_budget == 4
    assert qq.text_progress is False
    assert delivery_skip_reason(qq, None, now, settings) is None
    assert "60 分钟" in welcome_text("qq")
    assert "4 次" in welcome_text("qq")
    assert reminder_due(capability_for("feishu"), fresh, now, settings) is None
    almost = PeerLink(uuid4(), uuid4(), "peer", None, "msg", now - timedelta(minutes=40))
    assert reminder_due(qq, almost, now, settings) == almost.last_inbound_at
    assert reminder_due(qq, fresh, now, settings) is None


def test_bind_command_and_push_channel_list() -> None:
    """绑定码是独立指令；渠道列表以勾选为准，微信开关只是其中一项。"""
    assert parse_inbound("/bind ab12cd34").kind == "bind"
    assert parse_inbound("/bind ab12cd34").argument == "ab12cd34"
    assert parse_inbound("同意").kind == "approve"
    assert normalize_push_channels(True, None) == (True, ["ilink"])
    assert normalize_push_channels(False, ["feishu", "qq", "feishu", "wecom"]) == (False, ["feishu", "qq"])
    assert apply_wechat_flag(["feishu"], True) == ["feishu", "ilink"]
    assert apply_wechat_flag(["feishu", "ilink"], False) == ["feishu"]
    assert "工作台账号" in bind_instructions("dingtalk")


def test_parsers_keep_groups_out_of_chat() -> None:
    """群消息被标成群，单聊才带着平台用户标识。"""
    feishu = parse_feishu_event(
        {
            "event": {
                "sender": {"sender_id": {"open_id": "ou_1"}},
                "message": {
                    "message_id": "om_1",
                    "chat_type": "p2p",
                    "message_type": "text",
                    "content": '{"text":"你好"}',
                },
            },
        }
    )
    assert feishu is not None and feishu.is_group is False and feishu.text == "你好"
    group = parse_feishu_event(
        {
            "event": {"message": {"message_id": "om_2", "chat_type": "group", "message_type": "text", "content": "{}"}},
        }
    )
    assert group is not None and group.is_group is True
    card = parse_feishu_card(
        {
            "header": {"event_id": "evt"},
            "event": {"operator": {"open_id": "ou_1"}, "action": {"value": {"decision": "approve", "code": "AB23"}}},
        }
    )
    assert card is not None and card.text == "同意 AB23"
    ding = parse_dingtalk_message(
        {
            "conversationType": "1",
            "senderStaffId": "user1",
            "msgId": "m",
            "msgtype": "text",
            "text": {"content": " 在吗 "},
        }
    )
    assert ding.is_group is False and ding.text == "在吗"
    grouped_ding = parse_dingtalk_message(
        {
            "conversationType": "2",
            "msgId": "g",
            "msgtype": "text",
            "text": {"content": "群"},
        }
    )
    assert grouped_ding.is_group
    qq = parse_qq_dispatch(
        {
            "t": "C2C_MESSAGE_CREATE",
            "d": {"id": "mid", "content": "hi", "author": {"user_openid": "oid"}, "message_type": 0},
        }
    )
    assert qq is not None and qq.reply_message_id == "mid" and qq.is_group is False
    grouped = parse_qq_dispatch(
        {
            "t": "GROUP_AT_MESSAGE_CREATE",
            "d": {"id": "g1", "content": "@bot", "author": {"member_openid": "m"}},
        }
    )
    assert grouped is not None and grouped.is_group is True
    assert api_base(True).startswith("https://sandbox.")


@pytest.mark.asyncio
async def test_outbound_requests_match_official_shapes() -> None:
    """出站 URL、身份头和错误分类按各平台当前文档。"""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/tenant_access_token/internal"):
            return httpx.Response(200, json={"code": 0, "tenant_access_token": "t-1", "expire": 7200})
        if request.url.path.endswith("/messages") and "feishu" in str(request.url):
            return httpx.Response(200, json={"code": 0})
        if request.url.path.endswith("/oauth2/accessToken"):
            return httpx.Response(200, json={"accessToken": "d-1", "expireIn": 7200})
        if request.url.path.endswith("/batchSend"):
            return httpx.Response(200, json={"flowControlledStaffIdList": ["user1"]})
        if request.url.path.endswith("/getAppAccessToken"):
            return httpx.Response(200, json={"access_token": "q-1", "expires_in": 7200})
        if "/v2/users/" in request.url.path:
            return httpx.Response(400, json={"message": "not friend"})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http:
        app = AppRecord(uuid4(), uuid4(), "feishu", "cli_1", "active", secret="sec")
        feishu = FeishuClient(http)
        await feishu.send_text(app, "ou_1", "你好")
        feishu_send = seen[-1]
        assert feishu_send.url.params["receive_id_type"] == "open_id"
        assert feishu_send.headers["authorization"] == "Bearer t-1"
        ding = DingTalkClient(http)
        ding_app = AppRecord(uuid4(), uuid4(), "dingtalk", "appkey", "active", robot_code="robot", secret="sec")
        with pytest.raises(ChannelSendError) as limited:
            await ding.send_text(ding_app, "user1", "你好")
        assert limited.value.reason == "flow_control" and limited.value.retryable is False
        qq = QQBotClient(http)
        qq_app = AppRecord(uuid4(), uuid4(), "qq", "123", "active", secret="sec")
        with pytest.raises(ChannelSendError) as rejected:
            await qq.send_text(qq_app, "openid", "你好", msg_id="mid", msg_seq=1)
        assert rejected.value.reason == "not_friend"
    assert classify_dingtalk_send(400, {"code": "robot.oto.notExist"}).reason == "no_prior_chat"
    assert classify_dingtalk_send(400, {"code": "chatbotId.notAllow.sendOTO"}).retryable is False


class _Repo:
    """只覆盖未绑定入站需要的存储方法。"""

    def __init__(self) -> None:
        self.events: list[tuple[str, str | None]] = []
        self.cleared = False
        self.touched = False

    async def record_app_event(
        self,
        app_id: object,
        message_id: str,
        peer_id: str,
        status: str,
        reason: str | None,
        excerpt: str,
    ) -> bool:
        del app_id, peer_id, excerpt
        self.events.append((message_id, reason if status == "skipped" else status))
        return message_id != "dup"

    async def redeem_bind_code(self, channel_type: str, peer_id: str, code: str) -> AccountRecord | None:
        del channel_type
        if code != "ABCD2345":
            return None
        return AccountRecord(
            uuid4(),
            uuid4(),
            uuid4(),
            "feishu",
            "cli",
            peer_id,
            "",
            "",
            "active",
            None,
            datetime.now(UTC),
            welcome_pending=True,
        )

    async def clear_welcome(self, account_id: object) -> None:
        del account_id
        self.cleared = True

    async def touch_inbound(
        self,
        account_id: object,
        workspace_id: object,
        peer_id: str,
        context_token: str,
        at: datetime,
    ) -> None:
        del account_id, workspace_id, peer_id, context_token, at
        self.touched = True


class _Bus:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.msg_ids: list[str] = []

    async def send_app_text(self, app: AppRecord, peer_id: str, text: str, msg_id: str = "") -> None:
        del app, peer_id
        self.sent.append(text)
        self.msg_ids.append(msg_id)

    async def send_text(self, account: AccountRecord, to_user_id: str, context_token: str, text: str) -> None:
        del account, to_user_id, context_token
        self.sent.append(text)

    async def send_typing(self, account: AccountRecord, to_user_id: str, context_token: str, active: bool) -> None:
        del account, to_user_id, context_token, active


def _settings() -> Settings:
    from cryptography.fernet import Fernet
    from pydantic import SecretStr

    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        environment="test",
        task_scheduler_enabled=False,
        schedule_enabled=False,
        knowledge_enabled=False,
        channel_token_key=SecretStr(Fernet.generate_key().decode()),
    )


@pytest.mark.asyncio
async def test_unbound_user_gets_instructions_and_bind_does_not_guess() -> None:
    """没有绑定码时不创建账号；正确的码才会绑定到发码的人。"""
    repo = _Repo()
    bus = _Bus()
    handler = InboundHandler(_settings(), repo, bus, object(), object(), object(), object())  # type: ignore[arg-type]
    app = AppRecord(uuid4(), uuid4(), "feishu", "cli", "active", secret="sec")
    from app.channels.inbound import InboundEvent

    await handler.handle_unbound(app, InboundEvent("g1", "ou", "群里说话", True))
    assert repo.events == [("g1", "group")]
    assert bus.sent == []
    await handler.handle_unbound(app, InboundEvent("m1", "ou", "你好", False))
    assert "绑定码" in bus.sent[-1]
    assert not any(item[0] == "m1" and item[1] not in {"received", None} for item in repo.events)
    await handler.handle_unbound(app, InboundEvent("m2", "ou", "/bind NOPE1234", False))
    assert "不正确或已过期" in bus.sent[-1]
    await handler.handle_unbound(app, InboundEvent("m3", "ou", "/bind ABCD2345", False, reply_message_id="om-bind"))
    assert bus.sent[-1].startswith("已绑定飞书")
    assert "超过 24 小时没有发消息" not in bus.sent[-1]
    assert repo.cleared is True
    assert repo.touched is True
    assert bus.msg_ids[-1] == "om-bind"


class _BoundRepo:
    """已经绑在当前机器人上的用户。"""

    def __init__(self) -> None:
        self.app = AppRecord(uuid4(), uuid4(), "feishu", "cli", "active", secret="sec")

    async def active_app(self, channel_type: str) -> AppRecord:
        del channel_type
        return self.app

    async def account_for_user(self, user_id: object, channel_type: str) -> AccountRecord:
        del user_id
        return AccountRecord(
            uuid4(),
            uuid4(),
            uuid4(),
            channel_type,
            "cli",
            "ou",
            "",
            "",
            "active",
            None,
            datetime.now(UTC),
            app_id=self.app.id,
        )


@pytest.mark.asyncio
async def test_bound_user_cannot_mint_another_bind_code() -> None:
    """已绑定的人不能再发绑定码，避免别人拿码把账号转走。"""
    service = EnterpriseChannelService(_BoundRepo(), object())  # type: ignore[arg-type]
    with pytest.raises(ApplicationError) as caught:
        await service.issue_code(ResourceScope(uuid4(), uuid4()), "feishu")
    assert caught.value.code == "CHANNEL_ALREADY_BOUND"
