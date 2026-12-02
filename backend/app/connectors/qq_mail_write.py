"""按成员审批的内容向 QQ 邮箱提交纯文本邮件。"""

from __future__ import annotations

import asyncio
import re
import smtplib
import ssl
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from email import policy
from email.header import Header
from email.headerregistry import Address, AddressHeader, BaseHeader
from email.message import EmailMessage
from email.parser import BytesHeaderParser
from email.utils import format_datetime, make_msgid
from threading import Event
from time import monotonic
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator

from app.connectors import qq_mail
from app.connectors.base import ConnectorError
from app.services.personal_credentials import read_credentials

if TYPE_CHECKING:
    from uuid import UUID

    from app.capabilities.spec import ToolContext
    from app.schemas.auth import ResourceScope

_SMTP_HOST = "smtp.qq.com"
_SMTP_PORT = 465
_SMTP_ACCEPTED = 250
_SMTP_RECIPIENT_FORWARDED = 251
_SMTP_REJECTION_CLASSES = {4, 5}
_SOCKET_TIMEOUT_SECONDS = 8
_SEND_TIMEOUT_SECONDS = 25
_MAX_RECIPIENTS = 20
_MAX_ADDRESS_LENGTH = 254
_MAX_LOCAL_LENGTH = 64
_MAX_SUBJECT_LENGTH = 300
_MAX_BODY_LENGTH = 20_000
_HEADER_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\u2028\u2029]")
_BODY_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]")
_ATOM = r"[A-Za-z0-9!#$%&'*+/=?^_\x60{|}~-]+"
_DOT_ATOM = rf"{_ATOM}(?:\.{_ATOM})*"
_DNS_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_ADDRESS = re.compile(rf"{_DOT_ATOM}@{_DNS_LABEL}(?:\.{_DNS_LABEL})*")
_MESSAGE_ID = re.compile(rf"<{_DOT_ATOM}@(?:{_DOT_ATOM}|\[[!-Z^-~]*\])>")


@dataclass(frozen=True, repr=False)
class _PreparedMail:
    """固定审批卡展示的内容及生成审批的运行身份。"""

    run_id: UUID
    scope: ResourceScope
    sender: str
    recipients: tuple[str, ...]
    subject: str
    body: str
    in_reply_to: str | None


class _MailArgs(BaseModel):
    """邮件内容经校验后只在本次待审批调用中保留。"""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    body: str = Field(min_length=1, max_length=_MAX_BODY_LENGTH, repr=False, description="即将发送的纯文本邮件正文")
    _prepared: _PreparedMail | None = PrivateAttr(default=None)
    _consumed: bool = PrivateAttr(default=False)

    @field_validator("body")
    @classmethod
    def validate_body(cls, value: str) -> str:
        """保留正文内容，并统一 SMTP 文本换行在预览中的表示。"""
        if not value.strip() or _BODY_CONTROL.search(value):
            raise ValueError("请输入有效的纯文本邮件正文")
        return value.replace("\r\n", "\n").replace("\r", "\n")


class SendMessageArgs(_MailArgs):
    """发送一封包含确定收件人、主题和正文的邮件。"""

    to: list[str] = Field(
        min_length=1, max_length=_MAX_RECIPIENTS, repr=False, description="收件邮箱地址列表，每项仅填写邮箱地址"
    )
    subject: str = Field(min_length=1, max_length=_MAX_SUBJECT_LENGTH, repr=False, description="单行邮件主题")

    @field_validator("to")
    @classmethod
    def validate_recipients(cls, value: list[str]) -> list[str]:
        """每项仅接收单个 SMTP 邮箱地址，并防止同一地址重复投递。"""
        recipients = [address.strip(" ") for address in value]
        if not all(_is_address(address) for address in recipients):
            raise ValueError("请输入有效的收件邮箱地址")
        if len({address.casefold() for address in recipients}) != len(recipients):
            raise ValueError("收件邮箱地址不可重复")
        return recipients

    @field_validator("subject")
    @classmethod
    def validate_subject(cls, value: str) -> str:
        """约束主题为非空单行，避免在邮件头中注入其他字段。"""
        subject = value.strip(" ")
        if not subject or _HEADER_CONTROL.search(subject):
            raise ValueError("请输入有效的单行邮件主题")
        return subject


class ReplyMessageArgs(_MailArgs):
    """使用 QQ 收件箱来源 ID 回复原邮件。"""

    source_id: str = Field(pattern=qq_mail.SOURCE_ID_PATTERN, repr=False, description="QQ 邮箱读取工具返回的来源 ID")


WRITE_MODELS: dict[str, type[BaseModel]] = {"send_message": SendMessageArgs, "reply_message": ReplyMessageArgs}


def _is_address(address: str) -> bool:
    """验证可直接放入 SMTP 信封与邮件头的 ASCII 邮箱地址。"""
    local, _, _ = address.rpartition("@")
    return (
        len(address) <= _MAX_ADDRESS_LENGTH
        and len(local) <= _MAX_LOCAL_LENGTH
        and _ADDRESS.fullmatch(address) is not None
    )


async def _binding(context: ToolContext) -> tuple[str, str]:
    """通过运行身份读取仍启用的个人绑定，校验 SMTP 认证输入。"""
    async with context.factory() as session:
        credentials = await read_credentials(session, context.settings, context.scope, "qq_mail")
    sender = credentials.get("email", "").strip(" ")
    auth_code = credentials.get("auth_code", "").strip(" ")
    if not _is_address(sender) or re.fullmatch(r"[!-~]+", auth_code) is None:
        raise ConnectorError("not_logged_in", "请先绑定 QQ 邮箱地址和授权码")
    return sender, auth_code


def _reply_target(source_id: str, sender: str, auth_code: str) -> tuple[str, str, str]:
    """从原邮件解析唯一回复地址、显示主题和父邮件标识。"""
    raw = qq_mail.read_reply_headers(source_id, sender, auth_code)
    try:
        message = BytesHeaderParser(policy=policy.default).parsebytes(raw)
        if message.defects:
            raise ValueError
        addresses = message.get_all("Reply-To") or message.get_all("From") or []
        if (
            len(addresses) != 1
            or not isinstance(header := addresses[0], AddressHeader)
            or not isinstance(header, BaseHeader)
            or header.defects
            or len(header.addresses) != 1
            or any(group.display_name is not None for group in header.groups)
        ):
            raise ValueError
        recipient = header.addresses[0].addr_spec
        if not _is_address(recipient):
            raise ValueError
        message_ids = message.get_all("Message-ID") or []
        if len(message_ids) != 1 or _MESSAGE_ID.fullmatch(message_id := str(message_ids[0]).strip(" \t")) is None:
            raise ValueError
        subjects = message.get_all("Subject") or []
        if len(subjects) > 1:
            raise ValueError
        original = str(subjects[0]).replace("\t", " ").strip(" ") if subjects else ""
        subject = original if original.lower().startswith("re:") else f"Re: {original}".rstrip(" ")
        if len(subject) > _MAX_SUBJECT_LENGTH or _HEADER_CONTROL.search(subject):
            raise ValueError
    except (ValueError, IndexError, RecursionError):
        raise ConnectorError("invalid_output", "原邮件缺少可用的回复地址、主题或 Message-ID") from None
    return recipient, subject, message_id


async def approval_preview(arguments: BaseModel, context: ToolContext) -> dict[str, object]:
    """生成审批卡，固定审批通过后实际提交的邮件内容。"""
    if not isinstance(arguments, SendMessageArgs | ReplyMessageArgs):
        raise ConnectorError("invalid_arguments", "邮件参数无效")
    sender, auth_code = await _binding(context)
    message_id = None
    if isinstance(arguments, SendMessageArgs):
        recipients = tuple(arguments.to)
        subject = arguments.subject
        summary = "发送 QQ 邮件"
    else:
        recipient, subject, message_id = await asyncio.to_thread(_reply_target, arguments.source_id, sender, auth_code)
        recipients = (recipient,)
        summary = "回复 QQ 邮件"
    if arguments._prepared is not None or arguments._consumed:
        raise ConnectorError("invalid_arguments", "本次邮件已准备审批，请重新发起操作")
    mail = _PreparedMail(context.run_id, context.scope, sender, recipients, subject, arguments.body, message_id)
    arguments._prepared = mail
    return {
        "summary": summary,
        "sender": mail.sender,
        "to": list(mail.recipients),
        "subject": mail.subject,
        "body": mail.body,
    }


def _smtp_message(mail: _PreparedMail) -> tuple[bytes, str]:
    """以纯文本 MIME 组装邮件，并保留已审批正文的段落和末尾空行。"""
    message = EmailMessage(policy=policy.SMTP)
    message_id = make_msgid(domain=_SMTP_HOST)
    message["Date"] = format_datetime(datetime.now(UTC))
    message["Message-ID"] = message_id
    message["From"] = Address(addr_spec=mail.sender)
    message["To"] = tuple(Address(addr_spec=address) for address in mail.recipients)
    if mail.in_reply_to:
        message["In-Reply-To"] = mail.in_reply_to
        message["References"] = mail.in_reply_to
    text = mail.body.replace("\n", "\r\n").encode("utf-8")
    message.set_content(text, maintype="text", subtype="plain", cte="base64", params={"charset": "utf-8"})
    # 先编码原样主题，防止邮件库把用户输入中的 MIME 编码文本提前解码。
    subject = Header(mail.subject, "utf-8", header_name="Subject").encode(linesep="\r\n")
    return f"Subject: {subject}\r\n".encode("ascii") + message.as_bytes(), message_id


def _before_smtp_command(client: smtplib.SMTP_SSL, deadline: float, stopped: Event) -> None:
    """在每阶段缩短套接字超时，防止调用结束后继续新的 SMTP 命令。"""
    seconds_left = deadline - monotonic()
    if stopped.is_set() or seconds_left <= 0:
        raise TimeoutError
    if client.sock is not None:
        client.sock.settimeout(min(_SOCKET_TIMEOUT_SECONDS, seconds_left))


def _outcome_unknown() -> ConnectorError:
    """返回固定提示，避免把服务端应答或私人邮件内容暴露给审计。"""
    return ConnectorError("outcome_unknown", "QQ 邮箱未确认是否接收邮件，请先核对发送结果，避免重复发送")


def _submit(mail: _PreparedMail, auth_code: str, stopped: Event) -> str:
    """全部收件人已被服务器接受后，仅提交一次正文。"""
    wire, message_id = _smtp_message(mail)
    deadline = monotonic() + _SEND_TIMEOUT_SECONDS
    submitting = False
    try:
        client = smtplib.SMTP_SSL(
            _SMTP_HOST, _SMTP_PORT, context=ssl.create_default_context(), timeout=_SOCKET_TIMEOUT_SECONDS
        )
        try:
            _before_smtp_command(client, deadline, stopped)
            client.login(mail.sender, auth_code)
            _before_smtp_command(client, deadline, stopped)
            code, _ = client.mail(mail.sender)
            if code != _SMTP_ACCEPTED:
                raise ConnectorError("message_rejected", "QQ 邮箱拒绝当前发件地址")
            for recipient in mail.recipients:
                _before_smtp_command(client, deadline, stopped)
                code, _ = client.rcpt(recipient)
                if code not in (_SMTP_ACCEPTED, _SMTP_RECIPIENT_FORWARDED):
                    raise ConnectorError("recipient_rejected", "QQ 邮箱拒绝至少一个收件地址，本次邮件未发送")
            _before_smtp_command(client, deadline, stopped)
            submitting = True
            code, _ = client.data(wire)
            if code // 100 in _SMTP_REJECTION_CLASSES:
                raise ConnectorError("message_rejected", "QQ 邮箱拒绝接收本次邮件")
            if code != _SMTP_ACCEPTED:
                raise _outcome_unknown()
        finally:
            # 已获 DATA 应答时，断开连接期间的错误不能改变交付结果。
            with suppress(OSError):
                client.close()
    except smtplib.SMTPAuthenticationError:
        raise ConnectorError("auth_failed", "QQ 邮箱授权失败，请检查 SMTP 开关和授权码") from None
    except smtplib.SMTPDataError:
        raise ConnectorError("message_rejected", "QQ 邮箱拒绝接收本次邮件") from None
    except OSError as exc:
        if submitting:
            raise _outcome_unknown() from None
        if isinstance(exc, TimeoutError):
            raise ConnectorError("timeout", "连接 QQ 邮箱发送服务超时") from None
        if isinstance(exc, smtplib.SMTPException) and not isinstance(exc, smtplib.SMTPServerDisconnected):
            raise ConnectorError("command_failed", "QQ 邮箱发送服务拒绝了请求") from None
        raise ConnectorError("network_error", "QQ 邮箱发送服务连接中断") from None
    return message_id


async def execute(arguments: BaseModel, context: ToolContext) -> object:
    """消费一次已准备的邮件，按重新核验的本人绑定提交。"""
    if not isinstance(arguments, _MailArgs) or arguments._prepared is None:
        raise ConnectorError("invalid_arguments", "邮件缺少有效的审批内容")
    mail = arguments._prepared
    arguments._prepared = None
    arguments._consumed = True
    if mail.run_id != context.run_id or mail.scope != context.scope:
        raise ConnectorError("approval_target_changed", "邮件审批所属身份已变化，请重新发起审批")
    sender, auth_code = await _binding(context)
    if sender != mail.sender:
        raise ConnectorError("approval_target_changed", "QQ 邮箱绑定已变化，请重新发起审批")
    stopped = Event()
    try:
        message_id = await asyncio.to_thread(_submit, mail, auth_code, stopped)
    except asyncio.CancelledError:
        # 协程取消无法直接停止阻塞线程，发送前仍需检查本次调用是否结束。
        stopped.set()
        raise
    return {"status": "accepted", "recipient_count": len(mail.recipients), "message_id": message_id}


def audit(arguments: BaseModel, result: object) -> dict[str, object]:
    """通用审计仅保存服务器接受状态与收件人数。"""
    if isinstance(result, dict) and result.get("status") == "accepted":
        count = result.get("recipient_count")
        if type(count) is int and 1 <= count <= _MAX_RECIPIENTS:
            return {"status": "accepted", "recipient_count": count}
    return {}
