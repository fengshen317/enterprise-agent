"""ONLYOFFICE 签名、同源传输及在线草稿格式。"""

import base64
import hashlib
import hmac
import io
import json
import time
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Any, cast
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID
from xml.etree.ElementTree import ParseError
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

import httpx
from defusedxml import DefusedXmlException  # type: ignore[import-untyped]
from defusedxml.ElementTree import fromstring  # type: ignore[import-untyped]
from openpyxl import Workbook  # type: ignore[import-untyped]
from pydantic import BaseModel

from app.core.config import Settings
from app.core.errors import ApplicationError
from app.schemas.auth import ResourceScope
from app.schemas.knowledge_editing import EditorCallback

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
TICKET_LIFETIME_SECONDS = 300
OFFICE_TIMEOUT_SECONDS = 30
PACKAGE_CONTENT_TYPES = (
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    "</Types>"
)
PACKAGE_RELS = (
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
    'Target="word/document.xml"/></Relationships>'
)
BLANK_DOCUMENT = (
    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    "<w:body><w:p/><w:sectPr><w:pgSz w:w=\"11906\" w:h=\"16838\"/></w:sectPr></w:body></w:document>"
)


class OfficeFileType(StrEnum):
    """支持在线编辑并保持原格式保存的文件类型。"""

    DOCX = "docx"
    XLSX = "xlsx"

    @classmethod
    def detect(cls, filename: str) -> "OfficeFileType | None":
        """按文件后缀识别工作稿格式。"""
        extension = PurePosixPath(filename).suffix.lower().lstrip(".")
        return cls(extension) if extension in cls._value2member_map_ else None

    @property
    def mime(self) -> str:
        """返回编辑服务和对象存储使用的媒体类型。"""
        return XLSX_MIME if self == self.XLSX else DOCX_MIME

    @property
    def editor_type(self) -> str:
        """选择 ONLYOFFICE 的表格或文档编辑器。"""
        return "cell" if self == self.XLSX else "word"

    def blank(self) -> bytes:
        """生成指定格式的空白草稿。"""
        if self == self.DOCX:
            return blank_docx()
        workbook = Workbook()
        buffer = io.BytesIO()
        workbook.save(buffer)
        workbook.close()
        return buffer.getvalue()


def blank_docx() -> bytes:
    """创建可被常用编辑器打开的空白 DOCX。"""
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", PACKAGE_CONTENT_TYPES)
        archive.writestr("_rels/.rels", PACKAGE_RELS)
        archive.writestr("word/document.xml", BLANK_DOCUMENT)
    return buffer.getvalue()


def validate_docx(content: bytes, limit: int) -> None:
    """验证大小、结构和未启用宏的 Word 文档。"""
    validate_office_file(content, limit, OfficeFileType.DOCX)


def validate_office_file(content: bytes, limit: int, file_type: OfficeFileType) -> None:
    """校验上传或回调原件与草稿格式一致，并拒绝启用宏的 OOXML。"""
    if len(content) > limit:
        raise ApplicationError("KNOWLEDGE_FILE_TOO_LARGE", "文件超过允许大小", 413)
    try:
        with ZipFile(io.BytesIO(content)) as archive:
            entries = archive.infolist()
            names = {entry.filename.lower() for entry in entries}
            part = "xl/workbook.xml" if file_type == OfficeFileType.XLSX else "word/document.xml"
            if (part not in names or any(name.endswith("vbaproject.bin") for name in names)
                    or sum(entry.file_size for entry in entries) > limit * 10):
                raise BadZipFile("unsupported package")
            catalog = archive.getinfo("[Content_Types].xml")
            if catalog.file_size > min(limit, 1024 * 1024):
                raise BadZipFile("unsupported content types")
            content_types = {
                item.get("PartName", "").lower(): item.get("ContentType", "").lower()
                for item in fromstring(archive.read(catalog))
            }
            if (content_types.get(f"/{part}") != f"{file_type.mime}.main+xml"
                    or any("macroenabled" in mime for mime in content_types.values())):
                raise BadZipFile("unsupported package")
    except (BadZipFile, DefusedXmlException, KeyError, ParseError, RuntimeError, ValueError) as exc:
        kind = file_type.upper()
        raise ApplicationError(f"KNOWLEDGE_EDITOR_{kind}", f"请使用有效且未启用宏的 {kind} 文件", 422) from exc


def _encode(value: bytes) -> str:
    """以 JWT 使用的无填充格式编码。"""
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _decode(value: str) -> bytes:
    """补齐填充并校验 Base64 字符。"""
    return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)


class OfficeAccessTicket(BaseModel):
    """取件凭证只针对一个对象 ID 和发起人。"""

    kind: str
    user: UUID
    workspace: UUID
    target: UUID
    epoch: int = 0
    checkpoint: str = ""
    exp: int

    @property
    def scope(self) -> ResourceScope:
        """还原签发时的用户身份，供服务端重新鉴权。"""
        return ResourceScope(user_id=self.user, workspace_id=self.workspace)


@dataclass(frozen=True)
class KnowledgeOffice:
    """提供后端到编辑服务的签名与受限 HTTP 调用。"""

    browser_url: str
    internal_url: str
    platform_url: str
    secret: bytes

    @classmethod
    def configured(cls, settings: Settings) -> "KnowledgeOffice | None":
        """配置缺失时保持在线编辑入口不可用。"""
        urls = tuple(
            value.strip().rstrip("/")
            for value in (
                settings.knowledge_editor_url, settings.knowledge_editor_internal_url,
                settings.knowledge_editor_platform_url,
            )
        )
        for value in urls:
            parts = urlsplit(value)
            if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
                return None
            if parts.query or parts.fragment:
                return None
        try:
            secret = (
                settings.knowledge_editor_secret_file.read_text(encoding="utf-8").strip()
                if settings.knowledge_editor_secret_file is not None
                else settings.knowledge_editor_secret.get_secret_value().strip()
            )
        except OSError:
            return None
        return cls(urls[0], urls[1], urls[2], secret.encode()) if len(secret) >= 32 else None

    def sign(self, data: dict[str, Any], *, short_lived: bool = False) -> str:
        """签发使用固定 HS256 算法的令牌。"""
        header = _encode(b'{"alg":"HS256","typ":"JWT"}')
        claims = {**data, "exp": int(time.time()) + TICKET_LIFETIME_SECONDS} if short_lived else data
        body = _encode(json.dumps(claims, separators=(",", ":"), ensure_ascii=False).encode())
        message = f"{header}.{body}"
        signature = _encode(hmac.digest(self.secret, message.encode("ascii"), hashlib.sha256))
        return f"{message}.{signature}"

    def _verified(self, token: str) -> dict[str, Any]:
        """在解释任何业务字段前检查签名和算法。"""
        try:
            head, payload, signature = token.split(".")
            expected = hmac.digest(self.secret, f"{head}.{payload}".encode("ascii"), hashlib.sha256)
            if not hmac.compare_digest(expected, _decode(signature)) or json.loads(_decode(head)).get("alg") != "HS256":
                raise ValueError("bad signature")
            data = json.loads(_decode(payload))
            if not isinstance(data, dict):
                raise ValueError("invalid data")
            if "exp" in data and (not isinstance(data["exp"], int) or data["exp"] <= time.time()):
                raise ValueError("expired")
            return cast(dict[str, Any], data)
        except (AttributeError, ValueError, UnicodeError) as exc:
            raise ApplicationError("KNOWLEDGE_EDITOR_TOKEN", "编辑服务凭证无效或已失效", 403) from exc

    def signed_source(
        self, scope: ResourceScope, target: UUID, kind: str, epoch: int = 0, *, checkpoint: str = "",
    ) -> str:
        """返回供文档服务使用的短效来源地址。"""
        ticket = OfficeAccessTicket(
            kind=kind, workspace=scope.workspace_id, user=scope.user_id, target=target, epoch=epoch,
            checkpoint=checkpoint,
            exp=int(time.time()) + TICKET_LIFETIME_SECONDS,
        )
        return self.source_address(self.sign(ticket.model_dump(mode="json")))

    def source_address(self, token: str) -> str:
        """重建文档服务下载签名所覆盖的精确地址。"""
        return f"{self.platform_url}/api/knowledge-office/content?ticket={token}"

    def access_ticket(self, token: str, authorization: str) -> OfficeAccessTicket:
        """只接受文档服务签发的下载通知与匹配的工作稿票据。"""
        try:
            claims = self._bearer(authorization)
            if claims.get("operation") not in {None, "download"} or claims.get("payload") != {
                "url": self.source_address(token),
            }:
                raise ValueError("source mismatch")
            return OfficeAccessTicket.model_validate(self._verified(token))
        except ValueError as exc:
            raise ApplicationError("KNOWLEDGE_EDITOR_TOKEN", "编辑服务凭证用途无效", 403) from exc

    def _bearer(self, header: str) -> dict[str, Any]:
        """解码文档服务默认 Authorization 请求头。"""
        try:
            scheme, signed = header.split(" ", 1)
            if scheme.lower() != "bearer":
                raise ValueError("bad auth scheme")
            return self._verified(signed)
        except ValueError as exc:
            raise ApplicationError("KNOWLEDGE_EDITOR_TOKEN", "编辑服务凭证无效或已失效", 403) from exc

    def callback(self, token: str) -> EditorCallback:
        """按文档服务请求头协议验证已签名的回调正文。"""
        try:
            claims = self._bearer(token)
            if claims.get("operation") not in {None, "callback"}:
                raise ValueError("wrong signed operation")
            return EditorCallback.model_validate(claims["payload"])
        except (KeyError, ValueError) as exc:
            raise ApplicationError("KNOWLEDGE_EDITOR_TOKEN", "编辑服务回调未通过验证", 403) from exc

    def _internal_source(self, url: str) -> str:
        """将可信编辑服务下载地址映射到内网，拒绝跨主机下载。"""
        parts = urlsplit(url)
        if parts.username is not None or parts.fragment:
            raise ApplicationError("KNOWLEDGE_EDITOR_SOURCE", "编辑服务返回的保存地址无效", 502)
        internal = urlsplit(self.internal_url)
        for allowed in (internal, urlsplit(self.browser_url)):
            if (parts.scheme, parts.netloc) != (allowed.scheme, allowed.netloc):
                continue
            prefix = allowed.path.rstrip("/")
            if not parts.path.startswith(f"{prefix}/"):
                continue
            path = f"{internal.path.rstrip('/')}{parts.path[len(prefix):]}"
            return urlunsplit((internal.scheme, internal.netloc, path, parts.query, ""))
        raise ApplicationError("KNOWLEDGE_EDITOR_SOURCE", "编辑服务返回的保存地址无效", 502)

    async def download(self, url: str, limit: int) -> bytes:
        """按配置的内网地址流式获取编辑结果并限制大小。"""
        source = self._internal_source(url)
        try:
            async with httpx.AsyncClient(timeout=OFFICE_TIMEOUT_SECONDS, trust_env=False) as client:
                async with client.stream("GET", source, follow_redirects=False) as response:
                    response.raise_for_status()
                    content = bytearray()
                    async for chunk in response.aiter_bytes():
                        content.extend(chunk)
                        if len(content) > limit:
                            raise ApplicationError("KNOWLEDGE_FILE_TOO_LARGE", "在线文件超过允许大小", 413)
                    return bytes(content)
        except httpx.HTTPError as exc:
            raise ApplicationError("KNOWLEDGE_EDITOR_DOWNLOAD", "编辑服务的保存文件暂时无法读取", 502) from exc

    async def disconnect(self, key: str, users: list[str]) -> None:
        """让被撤回的编辑期停止接收用户修改。"""
        if not users:
            return
        command = {"c": "drop", "key": key, "users": users}
        token = self.sign({"payload": command})
        async with httpx.AsyncClient(timeout=OFFICE_TIMEOUT_SECONDS, trust_env=False) as client:
            response = await client.post(
                f"{self.internal_url}/command", params={"shardkey": key},
                json=command, headers={"Authorization": f"Bearer {token}"},
            )
            response.raise_for_status()
            if response.json().get("error") not in {0, 1}:
                raise ValueError("document service could not disconnect collaborators")
