"""用协议替身验证审批内容、SMTP 接收结果与回复目标。"""

from __future__ import annotations

import asyncio
import hashlib
import imaplib
import smtplib
import ssl
from email import policy
from email.parser import BytesParser
from threading import Event
from unittest.mock import AsyncMock, MagicMock, call
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.capabilities.spec import ToolContext
from app.connectors import qq_mail_write
from app.connectors.base import ConnectorError
from app.core.config import Settings
from app.schemas.auth import ResourceScope

_EMAIL = "alice@qq.com"
_CODE = "test-authorization-code"
_RECIPIENTS = ["bob@example.com", "esme@example.net"]
_SOURCE = f"qq_mail:{hashlib.sha256(_EMAIL.encode()).hexdigest()[:24]}:INBOX:101:19"
_REPLY_HEADERS = (
    b"Subject: =?utf-8?b?5Lya6K6u?=\r\n"
    b"From: Origin <origin@example.com>\r\n"
    b"Reply-To: Service Desk <inbox@example.net>\r\n"
    b"Message-ID: <source.19@example.com>\r\n\r\n"
)


@pytest.fixture
def binding(monkeypatch: pytest.MonkeyPatch) -> tuple[ToolContext, AsyncMock]:
    """提供带可信成员信息的运行上下文和凭据读取替身。"""
    credentials = AsyncMock(return_value={"email": _EMAIL, "auth_code": _CODE})
    monkeypatch.setattr(qq_mail_write, "read_credentials", credentials)
    context = ToolContext(
        executor=MagicMock(),
        factory=MagicMock(),
        settings=Settings(_env_file=None, environment="test"),
        run_id=uuid4(),
        conversation_id=uuid4(),
        scope=ResourceScope(user_id=uuid4(), workspace_id=uuid4()),
    )
    return context, credentials


@pytest.fixture
def smtp(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """提供记录信封及邮件内容的 SMTP SSL 协议替身。"""
    factory = MagicMock()
    client = factory.return_value
    client.mail.return_value = (250, b"OK")
    client.rcpt.return_value = (250, b"OK")
    client.data.return_value = (250, b"OK")
    monkeypatch.setattr(smtplib, "SMTP_SSL", factory)
    return factory


@pytest.fixture
def imap(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """提供与搜索工具来源格式对应的只读收件箱。"""
    factory = MagicMock()
    client = factory.return_value.__enter__.return_value
    client.select.return_value = ("OK", [b"1"])
    client.response.return_value = ("UIDVALIDITY", [b"101"])
    client.uid.return_value = ("OK", [(b"1 (UID 19 BODY[HEADER.FIELDS]<0> {1}", _REPLY_HEADERS), b")"])
    monkeypatch.setattr(imaplib, "IMAP4_SSL", factory)
    return factory


async def test_send_uses_only_approved_values(binding: tuple[ToolContext, AsyncMock], smtp: MagicMock) -> None:
    """审批对照实际信封与 MIME，确保多收件人、正文及重复执行的边界。"""
    context, credentials = binding
    subject = "=?utf-8?b?5Lya6K6u?=  会议通知"
    arguments = qq_mail_write.SendMessageArgs(to=_RECIPIENTS, subject=f"  {subject}  ", body=" 报价 😄\r\n.第二行\n\n")
    preview = await qq_mail_write.approval_preview(arguments, context)
    assert preview == {
        "summary": "发送 QQ 邮件",
        "sender": _EMAIL,
        "to": _RECIPIENTS,
        "subject": subject,
        "body": " 报价 😄\n.第二行\n\n",
    }
    smtp.assert_not_called()
    arguments.to[:] = ["unexpected@example.org"]
    arguments.subject = "变更后主题"
    arguments.body = "变更后正文"
    result = await qq_mail_write.execute(arguments, context)
    assert isinstance(result, dict)
    assert result == {"status": "accepted", "recipient_count": 2, "message_id": result["message_id"]}
    assert credentials.await_count == 2
    assert credentials.await_args.args[1:] == (context.settings, context.scope, "qq_mail")
    assert smtp.call_args.args == ("smtp.qq.com", 465)
    tls = smtp.call_args.kwargs["context"]
    assert tls.verify_mode == ssl.CERT_REQUIRED
    assert tls.check_hostname
    client = smtp.return_value
    client.login.assert_called_once_with(_EMAIL, _CODE)
    client.mail.assert_called_once_with(_EMAIL)
    assert client.rcpt.call_args_list == [call(address) for address in _RECIPIENTS]
    client.data.assert_called_once()
    client.close.assert_called_once()
    wire = BytesParser(policy=policy.default).parsebytes(client.data.call_args.args[0])
    assert str(wire["From"]) == _EMAIL
    assert tuple(address.addr_spec for address in wire["To"].addresses) == tuple(_RECIPIENTS)
    assert str(wire["Subject"]) == subject
    assert wire.get_content() == " 报价 😄\r\n.第二行\r\n\r\n"
    assert wire.get_content_type() == "text/plain"
    assert str(wire["Message-ID"]) == result["message_id"]
    assert qq_mail_write.audit(arguments, result) == {"status": "accepted", "recipient_count": 2}
    with pytest.raises(ConnectorError, match="有效的审批内容"):
        await qq_mail_write.execute(arguments, context)
    with pytest.raises(ConnectorError, match="已准备审批"):
        await qq_mail_write.approval_preview(arguments, context)
    smtp.assert_called_once()


async def test_reply_resolves_once_in_readonly_inbox(
    binding: tuple[ToolContext, AsyncMock], smtp: MagicMock, imap: MagicMock
) -> None:
    """回复优先使用原邮件 Reply-To，并在审批后固定回复地址和线程标识。"""
    context, _ = binding
    arguments = qq_mail_write.ReplyMessageArgs(source_id=_SOURCE, body="收到")
    preview = await qq_mail_write.approval_preview(arguments, context)
    assert preview == {
        "summary": "回复 QQ 邮件",
        "sender": _EMAIL,
        "to": ["inbox@example.net"],
        "subject": "Re: 会议",
        "body": "收到",
    }
    client = imap.return_value.__enter__.return_value
    assert imap.call_args.args == ("imap.qq.com", 993)
    client.login.assert_called_once_with(_EMAIL, _CODE)
    client.select.assert_called_once_with("INBOX", readonly=True)
    client.uid.assert_called_once_with(
        "FETCH", "19", "(BODY.PEEK[HEADER.FIELDS (SUBJECT FROM REPLY-TO MESSAGE-ID)]<0.8192>)"
    )
    smtp.assert_not_called()
    await qq_mail_write.execute(arguments, context)
    imap.assert_called_once()
    smtp.return_value.rcpt.assert_called_once_with("inbox@example.net")
    wire = BytesParser(policy=policy.default).parsebytes(smtp.return_value.data.call_args.args[0])
    assert str(wire["In-Reply-To"]) == str(wire["References"]) == "<source.19@example.com>"
    assert str(wire["Subject"]) == "Re: 会议"
    assert wire.get_content() == "收到"


async def test_reply_falls_back_to_from(binding: tuple[ToolContext, AsyncMock], imap: MagicMock) -> None:
    """原信没有 Reply-To 时使用 From，保留已有回复主题前缀。"""
    context, _ = binding
    raw = b"Subject: RE: Status\r\nFrom: Origin <origin@example.com>\r\nMessage-ID: <source@example.com>\r\n\r\n"
    imap.return_value.__enter__.return_value.uid.return_value = ("OK", [(b"1 (UID 19", raw), b")"])
    arguments = qq_mail_write.ReplyMessageArgs(source_id=_SOURCE, body="收到")
    preview = await qq_mail_write.approval_preview(arguments, context)
    assert preview["to"] == ["origin@example.com"]
    assert preview["subject"] == "RE: Status"


@pytest.mark.parametrize(
    "raw",
    [
        b"From: origin@example.com\r\nMessage-ID: malformed\r\n\r\n",
        b"From: origin@example.com\r\n\r\n",
        b"Message-ID: <source@example.com>\r\n\r\n",
        _REPLY_HEADERS.replace(b"inbox@example.net>", b"inbox@example.net>, unexpected@example.net"),
        _REPLY_HEADERS.replace(b"Reply-To: Service Desk <inbox@example.net>", b"Reply-To: invalid"),
        _REPLY_HEADERS[:-2],
    ],
)
async def test_reply_rejects_missing_unsafe_or_partial_headers(
    binding: tuple[ToolContext, AsyncMock], smtp: MagicMock, imap: MagicMock, raw: bytes
) -> None:
    """原邮件的回复地址或线程标识含歧义时，不生成可用审批。"""
    context, _ = binding
    imap.return_value.__enter__.return_value.uid.return_value = ("OK", [(b"1 (UID 19", raw), b")"])
    arguments = qq_mail_write.ReplyMessageArgs(source_id=_SOURCE, body="收到")
    with pytest.raises(ConnectorError) as exc:
        await qq_mail_write.approval_preview(arguments, context)
    assert exc.value.code == "invalid_output"
    with pytest.raises(ConnectorError, match="有效的审批内容"):
        await qq_mail_write.execute(arguments, context)
    smtp.assert_not_called()


async def test_reply_rejects_other_mailbox_or_uid_validity(
    binding: tuple[ToolContext, AsyncMock], smtp: MagicMock, imap: MagicMock
) -> None:
    """他人邮箱来源与已失效 UID 都在读取邮件内容前停止。"""
    context, _ = binding
    for source in ("qq_mail:" + "0" * 24 + ":INBOX:101:19", _SOURCE.replace(":101:", ":102:")):
        arguments = qq_mail_write.ReplyMessageArgs(source_id=source, body="收到")
        with pytest.raises(ConnectorError) as exc:
            await qq_mail_write.approval_preview(arguments, context)
        assert exc.value.code == "not_found"
    imap.return_value.__enter__.return_value.uid.assert_not_called()
    smtp.assert_not_called()


async def test_binding_change_consumes_approval_without_sending(
    binding: tuple[ToolContext, AsyncMock], smtp: MagicMock
) -> None:
    """再次绑定另一邮箱即使恢复旧绑定也不能复用原发送批准。"""
    context, credentials = binding
    arguments = qq_mail_write.SendMessageArgs(to=_RECIPIENTS, subject="会议", body="改期")
    await qq_mail_write.approval_preview(arguments, context)
    credentials.return_value = {"email": "new@qq.com", "auth_code": _CODE}
    with pytest.raises(ConnectorError) as exc:
        await qq_mail_write.execute(arguments, context)
    assert exc.value.code == "approval_target_changed"
    credentials.return_value = {"email": _EMAIL, "auth_code": _CODE}
    with pytest.raises(ConnectorError, match="有效的审批内容"):
        await qq_mail_write.execute(arguments, context)
    smtp.assert_not_called()


async def test_rejected_recipient_prevents_all_delivery(
    binding: tuple[ToolContext, AsyncMock], smtp: MagicMock
) -> None:
    """部分收件地址不被接受时，整封邮件在 DATA 前终止。"""
    context, _ = binding
    arguments = qq_mail_write.SendMessageArgs(to=_RECIPIENTS, subject="会议", body="改期")
    await qq_mail_write.approval_preview(arguments, context)
    client = smtp.return_value
    client.rcpt.side_effect = [(250, b"OK"), (550, b"esme@example.net rejected")]
    with pytest.raises(ConnectorError) as exc:
        await qq_mail_write.execute(arguments, context)
    assert exc.value.code == "recipient_rejected"
    assert "esme@example.net" not in str(exc.value)
    assert exc.value.diagnostics == {}
    client.data.assert_not_called()
    client.close.assert_called_once()
    smtp.assert_called_once()


async def test_cancelled_before_data_never_submits(binding: tuple[ToolContext, AsyncMock], smtp: MagicMock) -> None:
    """协程在收件地址校验时取消后，阻塞工作线程不会继续提交正文。"""
    context, _ = binding
    arguments = qq_mail_write.SendMessageArgs(to=_RECIPIENTS, subject="会议", body="改期")
    await qq_mail_write.approval_preview(arguments, context)
    loop = asyncio.get_running_loop()
    reached_rcpt, closed = asyncio.Event(), asyncio.Event()
    finish_rcpt = Event()
    client = smtp.return_value

    def hold_rcpt(address: str) -> tuple[int, bytes]:
        """让取消与已发出的最后一条 RCPT 命令重叠。"""
        if address == _RECIPIENTS[-1]:
            loop.call_soon_threadsafe(reached_rcpt.set)
            if not finish_rcpt.wait(timeout=5):
                raise TimeoutError
        return 250, b"OK"

    client.rcpt.side_effect = hold_rcpt
    client.close.side_effect = lambda: loop.call_soon_threadsafe(closed.set)
    pending = asyncio.create_task(qq_mail_write.execute(arguments, context))
    try:
        await asyncio.wait_for(reached_rcpt.wait(), timeout=5)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
    finally:
        finish_rcpt.set()
    await asyncio.wait_for(closed.wait(), timeout=5)
    client.data.assert_not_called()


@pytest.mark.parametrize(
    ("failure", "expected_code"),
    [
        (TimeoutError(_CODE), "outcome_unknown"),
        (smtplib.SMTPServerDisconnected(_CODE), "outcome_unknown"),
        (smtplib.SMTPDataError(554, _CODE.encode()), "message_rejected"),
        ((554, _CODE.encode()), "message_rejected"),
    ],
)
async def test_data_failure_never_retries_or_discloses_server_details(
    binding: tuple[ToolContext, AsyncMock],
    smtp: MagicMock,
    failure: BaseException | tuple[int, bytes],
    expected_code: str,
) -> None:
    """DATA 明确拒绝与未知结果分别提示，且都不自动重试。"""
    context, _ = binding
    arguments = qq_mail_write.SendMessageArgs(to=_RECIPIENTS, subject="会议", body="改期")
    await qq_mail_write.approval_preview(arguments, context)
    client = smtp.return_value
    if isinstance(failure, BaseException):
        client.data.side_effect = failure
    else:
        client.data.return_value = failure
    with pytest.raises(ConnectorError) as exc:
        await qq_mail_write.execute(arguments, context)
    assert exc.value.code == expected_code
    assert _CODE not in str(exc.value)
    assert exc.value.diagnostics == {}
    client.data.assert_called_once()
    client.close.assert_called_once()
    smtp.assert_called_once()


@pytest.mark.parametrize(
    "extra",
    [
        {"to": ["bob@example.com\r\nBcc: hidden@example.com"]},
        {"to": ["display <bob@example.com>"]},
        {"to": ["bob@example.com", "BOB@example.com"]},
        {"subject": "会议\nBcc: hidden@example.com"},
        {"subject": "会议\u2028Bcc: hidden@example.com"},
        {"sender": "arbitrary@example.com"},
        {"body": "正文\x00"},
    ],
)
def test_arguments_reject_unapproved_message_fields(extra: dict[str, object]) -> None:
    """拒绝邮件头注入、非纯文本控制字符与模型指定发件人。"""
    with pytest.raises(ValidationError):
        qq_mail_write.SendMessageArgs.model_validate({"to": _RECIPIENTS, "subject": "会议", "body": "改期", **extra})
    with pytest.raises(ValidationError):
        qq_mail_write.ReplyMessageArgs.model_validate({"source_id": _SOURCE, "body": "收到", "to": _RECIPIENTS})
