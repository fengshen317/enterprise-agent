"""知识原件的私有 S3 存储与范围读取。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import re
from collections.abc import AsyncGenerator
from contextlib import suppress
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import TYPE_CHECKING

from boto3.session import Session
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from botocore.response import StreamingBody

if TYPE_CHECKING:
    from mypy_boto3_s3.type_defs import GetObjectOutputTypeDef, GetObjectRequestTypeDef

DEFAULT_CONTENT_TYPE = "application/octet-stream"
STREAM_CHUNK_BYTES = 64 * 1024
MAX_RANGE_HEADER_LENGTH = 128
CONNECT_TIMEOUT_SECONDS = 5
TOTAL_ATTEMPTS = 3
SINGLE_RANGE = re.compile(r"bytes=([0-9]*)-([0-9]*)", re.IGNORECASE | re.ASCII)
RESPONSE_RANGE = re.compile(r"bytes ([0-9]+)-([0-9]+)/([0-9]+)")


class KnowledgeObjectError(Exception):
    """对象存储操作失败，异常提示不包含上游响应或配置。"""


class KnowledgeObjectNotFound(KnowledgeObjectError):
    """对象键不存在。"""


class KnowledgeObjectConflict(KnowledgeObjectError):
    """对象键已指向不同的原件。"""


class KnowledgeObjectRangeError(KnowledgeObjectError):
    """请求范围无效或无法满足。"""

    def __init__(self, size: int) -> None:
        """记录生成 416 响应所需的完整对象长度。

        Args:
            size: 对象字节数。
        """
        super().__init__("原件不包含请求的字节范围")
        self.size = size


@dataclass(frozen=True)
class KnowledgeObjectInfo:
    """对象元数据，用于文件响应和上传恢复。"""

    content_type: str
    content_length: int
    sha256: str | None


@dataclass
class KnowledgeObjectRead:
    """已经打开的对象流和可直接转发的 HTTP 元数据。"""

    status_code: int
    content_type: str
    content_length: int
    content_range: str | None
    _body: StreamingBody = field(repr=False)
    _pending_read: asyncio.Task[bytes] | None = field(default=None, init=False, repr=False)
    _closed: bool = field(default=False, init=False, repr=False)

    async def stream(self) -> AsyncGenerator[bytes]:
        """按块读取文件，并在结束、失败或退出时释放连接。

        Yields:
            原件或请求范围内的字节。
        """
        try:
            while not self._closed:
                self._pending_read = asyncio.create_task(asyncio.to_thread(self._body.read, STREAM_CHUNK_BYTES))
                data = await asyncio.shield(self._pending_read)
                self._pending_read = None
                if not data or self._closed:
                    break
                yield data
        except (BotoCoreError, OSError) as exc:
            raise KnowledgeObjectError("读取知识原件失败") from exc
        finally:
            await self.close()

    async def close(self) -> None:
        """释放未消费或已中断的对象流，等待中的线程完成后安全回收。"""
        if self._closed:
            return
        self._closed = True
        if self._pending_read is None:
            self._body.close()
        else:
            # 正在读套接字时应避免在事件循环里同步关闭底层缓冲流。
            self._pending_read.add_done_callback(self._close_after_read)

    def _close_after_read(self, task: asyncio.Task[bytes]) -> None:
        """获取已取消请求的后台读取结果并关闭底层流。"""
        with suppress(Exception, asyncio.CancelledError):
            task.result()
        self._body.close()


def _normalize_range(value: str) -> str | None:
    """检查字节单段范围并规范化单位，端点由 S3 按对象大小解释。

    Args:
        value: 原始 Range 请求头。

    Returns:
        合法的范围请求头，或表示无效范围的 None。
    """
    if len(value) > MAX_RANGE_HEADER_LENGTH:
        return None
    match = SINGLE_RANGE.fullmatch(value.strip())
    if match is None:
        return None
    start, end = match.groups()
    if not start and (not end or int(end) == 0):
        return None
    if start and end and int(start) > int(end):
        return None
    return f"bytes={start}-{end}"


def _error_code(error: ClientError) -> str:
    """提取上游稳定错误码，不依赖错误文本或桶名称。"""
    return error.response.get("Error", {}).get("Code", "")


def _is_missing(error: ClientError) -> bool:
    """区分找不到原件，以及桶或服务配置故障。"""
    return _error_code(error) in {"404", "NoSuchKey", "NotFound"}


def _close_cancelled_open(task: asyncio.Task[GetObjectOutputTypeDef]) -> None:
    """释放取消后才到达的原件响应。"""
    with suppress(Exception, asyncio.CancelledError):
        task.result()["Body"].close()


class S3KnowledgeObjectStore:
    """使用 AWS SDK 对私有 S3 桶执行原件读写。"""

    def __init__(
        self,
        endpoint_url: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        region: str = "us-east-1",
        *,
        timeout: float = 30.0,
    ) -> None:
        """初始化可由多个请求共享的连接池。

        Args:
            endpoint_url: 内网 S3 服务地址。
            bucket: 序列使用的私有桶。
            access_key: 专用账号访问键。
            secret_key: 专用账号密钥。
            region: 对象服务签名区域。
            timeout: 单次读等待上限，单位为秒。
        """
        self._bucket = bucket
        self._client = Session().client(
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region,
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                connect_timeout=min(timeout, CONNECT_TIMEOUT_SECONDS),
                read_timeout=timeout,
                proxies={},
                retries={"mode": "standard", "total_max_attempts": TOTAL_ATTEMPTS},
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
        )

    async def put(self, key: str, content: bytes, content_type: str, sha256: str) -> None:
        """按版本键首次写入，同内容重试可复用已经保存的对象。

        Args:
            key: 服务端分配的对象键。
            content: 原件完整字节。
            content_type: 原件媒体类型。
            sha256: 调用方计算的十六进制 SHA-256。

        Raises:
            KnowledgeObjectError: 写入失败或校验失败。
            KnowledgeObjectConflict: 同键已有不同内容。
        """
        if hashlib.sha256(content).hexdigest() != sha256:
            raise KnowledgeObjectError("知识原件的 SHA-256 校验失败")
        md5 = base64.b64encode(hashlib.md5(content, usedforsecurity=False).digest()).decode("ascii")
        try:
            await asyncio.to_thread(
                self._client.put_object,
                Bucket=self._bucket,
                Key=key,
                Body=content,
                ContentType=content_type or DEFAULT_CONTENT_TYPE,
                ContentMD5=md5,
                Metadata={"sha256": sha256},
                IfNoneMatch="*",
            )
        except ClientError as exc:
            if _error_code(exc) not in {"412", "PreconditionFailed"}:
                raise KnowledgeObjectError("保存知识原件失败") from exc
            stored = await self.head(key)
            if stored.content_length != len(content) or stored.sha256 != sha256:
                raise KnowledgeObjectConflict("对象键已指向另一份知识原件") from exc
        except BotoCoreError as exc:
            raise KnowledgeObjectError("连接知识原件存储失败") from exc

    async def head(self, key: str) -> KnowledgeObjectInfo:
        """读取对象元数据，不打开内容流。

        Args:
            key: 服务端分配的对象键。

        Returns:
            文件类型、长度和已保存的 SHA-256。
        """
        try:
            result = await asyncio.to_thread(self._client.head_object, Bucket=self._bucket, Key=key)
        except ClientError as exc:
            if _is_missing(exc):
                raise KnowledgeObjectNotFound("知识原件不存在") from exc
            raise KnowledgeObjectError("获取知识原件信息失败") from exc
        except BotoCoreError as exc:
            raise KnowledgeObjectError("连接知识原件存储失败") from exc
        if "ContentLength" not in result:
            raise KnowledgeObjectError("知识原件存储未返回内容长度")
        return KnowledgeObjectInfo(
            result.get("ContentType", DEFAULT_CONTENT_TYPE),
            result["ContentLength"],
            result.get("Metadata", {}).get("sha256"),
        )

    async def open(self, key: str, byte_range: str | None = None) -> KnowledgeObjectRead:
        """打开完整文件或单字节范围，提前取得响应头。

        Args:
            key: 服务端分配的对象键。
            byte_range: 客户端可选的 Range 请求头。

        Returns:
            调用方需消费或关闭的原件流。

        Raises:
            KnowledgeObjectRangeError: 请求范围无法满足。
            KnowledgeObjectNotFound: 对象不存在。
            KnowledgeObjectError: 上游不可用或响应元数据不符合契约。
        """
        params: GetObjectRequestTypeDef = {"Bucket": self._bucket, "Key": key}
        if byte_range is not None:
            normalized = _normalize_range(byte_range)
            if normalized is None:
                raise KnowledgeObjectRangeError((await self.head(key)).content_length)
            params["Range"] = normalized
        pending = asyncio.create_task(asyncio.to_thread(self._client.get_object, **params))
        try:
            result = await asyncio.shield(pending)
        except asyncio.CancelledError:
            pending.add_done_callback(_close_cancelled_open)
            raise
        except ClientError as exc:
            if _is_missing(exc):
                raise KnowledgeObjectNotFound("知识原件不存在") from exc
            if byte_range is not None and (
                exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
                == HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE
                or _error_code(exc) in {"416", "InvalidRange", "RequestedRangeNotSatisfiable"}
            ):
                raise KnowledgeObjectRangeError((await self.head(key)).content_length) from exc
            raise KnowledgeObjectError("打开知识原件失败") from exc
        except BotoCoreError as exc:
            raise KnowledgeObjectError("连接知识原件存储失败") from exc

        status = result["ResponseMetadata"].get("HTTPStatusCode")
        expected_status = HTTPStatus.OK if byte_range is None else HTTPStatus.PARTIAL_CONTENT
        content_range = result.get("ContentRange")
        content_length = result.get("ContentLength")
        if (
            status != expected_status
            or content_length is None
            or content_length < 0
            or (byte_range is not None and (content_range is None or not RESPONSE_RANGE.fullmatch(content_range)))
        ):
            result["Body"].close()
            raise KnowledgeObjectError("知识原件存储响应的范围或长度无效")
        return KnowledgeObjectRead(
            int(expected_status),
            result.get("ContentType", DEFAULT_CONTENT_TYPE),
            content_length,
            content_range,
            result["Body"],
        )

    async def read(self, key: str, *, max_bytes: int | None = None) -> bytes:
        """读取解析器所需的完整原件，可限制进入解析器的字节数。

        Args:
            key: 服务端分配的对象键。
            max_bytes: 完整读取允许的最大字节数。

        Returns:
            完整原件字节。
        """
        opened = await self.open(key)
        if max_bytes is not None and opened.content_length > max_bytes:
            await opened.close()
            raise KnowledgeObjectError("知识原件超过允许的完整读取大小")
        return b"".join([block async for block in opened.stream()])

    async def delete(self, key: str) -> None:
        """按对象键幂等删除不再被引用的原件。

        Args:
            key: 服务端分配的对象键。
        """
        try:
            await asyncio.to_thread(self._client.delete_object, Bucket=self._bucket, Key=key)
        except ClientError as exc:
            if not _is_missing(exc):
                raise KnowledgeObjectError("删除知识原件失败") from exc
        except BotoCoreError as exc:
            raise KnowledgeObjectError("连接知识原件存储失败") from exc

    def close(self) -> None:
        """在应用关闭后释放共享连接池。"""
        self._client.close()
