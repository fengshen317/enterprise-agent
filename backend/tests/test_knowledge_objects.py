"""覆盖对象存储的 S3 请求、校验、范围契约和取消路径。"""

import asyncio
import base64
import hashlib
from collections.abc import Iterator
from io import BytesIO
from threading import Event
from unittest.mock import patch

import pytest
from botocore.response import StreamingBody
from botocore.stub import Stubber

from app.services.knowledge_objects import (
    STREAM_CHUNK_BYTES,
    KnowledgeObjectConflict,
    KnowledgeObjectError,
    KnowledgeObjectNotFound,
    KnowledgeObjectRangeError,
    S3KnowledgeObjectStore,
)

BUCKET = "knowledge-test"
KEY = "ws/workspace/kb/library/doc/document/v/version/original"
OBJECT = {"Bucket": BUCKET, "Key": KEY}
MIME = "application/pdf"
CONTENT = b"%PDF-1.7\n"
SHA256 = hashlib.sha256(CONTENT).hexdigest()
S3_METADATA = {"ContentLength": len(CONTENT), "ContentType": MIME, "Metadata": {"sha256": SHA256}}
PUT_PARAMS = {
    **OBJECT,
    "Body": CONTENT,
    "ContentType": MIME,
    "ContentMD5": base64.b64encode(hashlib.md5(CONTENT, usedforsecurity=False).digest()).decode("ascii"),
    "Metadata": {"sha256": SHA256},
    "IfNoneMatch": "*",
}


@pytest.fixture
def store() -> Iterator[S3KnowledgeObjectStore]:
    """为 SDK 命令替身提供具备真实参数模型的客户端。"""
    instance = S3KnowledgeObjectStore("http://s3.invalid:9000", BUCKET, "test-access", "test-secret")
    try:
        yield instance
    finally:
        instance.close()


async def test_put_head_and_delete(store: S3KnowledgeObjectStore) -> None:
    """校验摘要、条件写入、元数据及重复删除的 SDK 请求。"""
    with Stubber(store._client) as sdk:
        sdk.add_response("put_object", {}, PUT_PARAMS)
        sdk.add_response("head_object", S3_METADATA, OBJECT)
        sdk.add_response("delete_object", {}, OBJECT)
        sdk.add_response("delete_object", {}, OBJECT)
        with pytest.raises(KnowledgeObjectError, match="SHA-256"):
            await store.put(KEY, CONTENT + b"!", MIME, SHA256)
        await store.put(KEY, CONTENT, MIME, SHA256)
        info = await store.head(KEY)
        assert (info.content_length, info.content_type, info.sha256) == (len(CONTENT), MIME, SHA256)
        await store.delete(KEY)
        await store.delete(KEY)
        sdk.assert_no_pending_responses()


async def test_put_retry_checks_existing_immutable_object(store: S3KnowledgeObjectStore) -> None:
    """相同内容的重试可成功，已有不同内容时保留原件。"""
    with Stubber(store._client) as sdk:
        sdk.add_client_error("put_object", "PreconditionFailed", http_status_code=412, expected_params=PUT_PARAMS)
        sdk.add_response("head_object", S3_METADATA, OBJECT)
        sdk.add_client_error("put_object", "PreconditionFailed", http_status_code=412, expected_params=PUT_PARAMS)
        sdk.add_response("head_object", {**S3_METADATA, "Metadata": {"sha256": "different"}}, OBJECT)
        await store.put(KEY, CONTENT, MIME, SHA256)
        with pytest.raises(KnowledgeObjectConflict):
            await store.put(KEY, CONTENT, MIME, SHA256)
        sdk.assert_no_pending_responses()


async def test_read_full_object_in_bounded_chunks(store: S3KnowledgeObjectStore) -> None:
    """报告完整长度，向响应端分块传输，用尽字节后关闭上游流。"""
    payload = b"x" * (STREAM_CHUNK_BYTES + 1)
    raw = BytesIO(payload)
    with Stubber(store._client) as sdk:
        sdk.add_response(
            "get_object",
            {
                "Body": StreamingBody(raw, len(payload)),
                "ContentLength": len(payload),
                "ResponseMetadata": {"HTTPStatusCode": 200},
            },
            OBJECT,
        )
        opened = await store.open(KEY)
        assert (opened.status_code, opened.content_range, opened.content_length) == (200, None, len(payload))
        chunks = [chunk async for chunk in opened.stream()]
        assert [len(chunk) for chunk in chunks] == [STREAM_CHUNK_BYTES, 1]
        assert b"".join(chunks) == payload
        assert raw.closed
        sdk.assert_no_pending_responses()


@pytest.mark.parametrize("oversize", [False, True])
async def test_worker_read_applies_file_size_limit(store: S3KnowledgeObjectStore, oversize: bool) -> None:
    """完整读取保存正确字节，超限时在读内容前关闭响应体。"""
    raw = BytesIO(CONTENT)
    with Stubber(store._client) as sdk:
        sdk.add_response(
            "get_object",
            {**S3_METADATA, "Body": StreamingBody(raw, len(CONTENT)), "ResponseMetadata": {"HTTPStatusCode": 200}},
            OBJECT,
        )
        if oversize:
            with pytest.raises(KnowledgeObjectError, match="读取大小"):
                await store.read(KEY, max_bytes=len(CONTENT) - 1)
        else:
            assert await store.read(KEY, max_bytes=len(CONTENT)) == CONTENT
        assert raw.closed
        sdk.assert_no_pending_responses()


@pytest.mark.parametrize(
    ("header", "wire_header"), [("bytes=1-3", "bytes=1-3"), ("Bytes=-3", "bytes=-3"), ("bytes=6-", "bytes=6-")]
)
async def test_read_range(store: S3KnowledgeObjectStore, header: str, wire_header: str) -> None:
    """向 SDK 透传规范化单段范围，并转发 206 的上游元数据。"""
    offset = 1 if header == "bytes=1-3" else 6
    content_range = f"bytes {offset}-{offset + 2}/{len(CONTENT)}"
    raw = BytesIO(CONTENT[offset : offset + 3])
    with Stubber(store._client) as sdk:
        sdk.add_response(
            "get_object",
            {
                "Body": StreamingBody(raw, 3),
                "ContentType": MIME,
                "ContentLength": 3,
                "ContentRange": content_range,
                "ResponseMetadata": {"HTTPStatusCode": 206},
            },
            {**OBJECT, "Range": wire_header},
        )
        opened = await store.open(KEY, header)
        assert (opened.status_code, opened.content_type, opened.content_length) == (206, MIME, 3)
        assert opened.content_range == content_range
        assert b"".join([chunk async for chunk in opened.stream()]) == CONTENT[offset : offset + 3]
        assert raw.closed
        sdk.assert_no_pending_responses()


@pytest.mark.parametrize("header", ["bytes=99-", "bytes=0-1,3-5", "bytes=7-2", "bytes=-0", "bytes=-", "items=0-1"])
async def test_invalid_range_includes_full_size(store: S3KnowledgeObjectStore, header: str) -> None:
    """从 HEAD 取得完整对象大小，用于构造 416 的 Content-Range。"""
    with Stubber(store._client) as sdk:
        if header == "bytes=99-":
            sdk.add_client_error(
                "get_object", "InvalidRange", http_status_code=416, expected_params={**OBJECT, "Range": header}
            )
        sdk.add_response("head_object", S3_METADATA, OBJECT)
        with pytest.raises(KnowledgeObjectRangeError) as caught:
            await store.open(KEY, header)
        assert caught.value.size == len(CONTENT)
        sdk.assert_no_pending_responses()


async def test_missing_key_and_inaccessible_bucket_have_distinct_errors(store: S3KnowledgeObjectStore) -> None:
    """只有可判定的键缺失才能触发上层待上传恢复。"""
    with Stubber(store._client) as sdk:
        sdk.add_client_error("head_object", "404", http_status_code=404, expected_params=OBJECT)
        sdk.add_client_error("get_object", "NoSuchBucket", http_status_code=404, expected_params=OBJECT)
        with pytest.raises(KnowledgeObjectNotFound):
            await store.head(KEY)
        with pytest.raises(KnowledgeObjectError) as caught:
            await store.open(KEY)
        assert not isinstance(caught.value, KnowledgeObjectNotFound)
        sdk.assert_no_pending_responses()


async def test_close_before_first_byte(store: S3KnowledgeObjectStore) -> None:
    """支持客户端在文件流的第一次迭代前断开。"""
    raw = BytesIO(CONTENT)
    with Stubber(store._client) as sdk:
        sdk.add_response(
            "get_object",
            {**S3_METADATA, "Body": StreamingBody(raw, len(CONTENT)), "ResponseMetadata": {"HTTPStatusCode": 200}},
            OBJECT,
        )
        opened = await store.open(KEY)
        await opened.close()
        await opened.close()
        assert raw.closed
        assert [chunk async for chunk in opened.stream()] == []
        sdk.assert_no_pending_responses()


class _ObservableBody(BytesIO):
    """记录关闭和挂起的读取动作，避免测试使用固定等待。"""

    def __init__(self, *, block_read: bool = False) -> None:
        """构造测试响应体和线程同步事件。"""
        super().__init__(CONTENT)
        self.started = Event()
        self.released = Event()
        self.finished = Event()
        if not block_read:
            self.released.set()

    def read(self, size: int = -1) -> bytes:
        """按测试控制的时机返回对象字节。"""
        self.started.set()
        assert self.released.wait(3)
        return super().read(size)

    def close(self) -> None:
        """关闭字节流并通知测试。"""
        super().close()
        self.finished.set()


async def test_cancel_during_open_closes_late_response(store: S3KnowledgeObjectStore) -> None:
    """在读取响应头期间断开后，SDK 返回的迟到流仍会被关闭。"""
    raw = _ObservableBody(block_read=True)

    def get_object(**kwargs: str) -> dict[str, object]:
        """模拟在浏览器已退出后才到达的对象响应。"""
        assert kwargs == OBJECT
        raw.started.set()
        assert raw.released.wait(3)
        return {"Body": StreamingBody(raw, len(CONTENT))}

    with patch.object(store._client, "get_object", side_effect=get_object):
        pending = asyncio.create_task(store.open(KEY))
        try:
            assert await asyncio.to_thread(raw.started.wait, 3)
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
        finally:
            raw.released.set()
        assert await asyncio.to_thread(raw.finished.wait, 3)


async def test_cancel_during_read_closes_response(store: S3KnowledgeObjectStore) -> None:
    """在等待读取分块时传播取消，回收线程持有的对象流。"""
    raw = _ObservableBody(block_read=True)
    with Stubber(store._client) as sdk:
        sdk.add_response(
            "get_object",
            {**S3_METADATA, "Body": StreamingBody(raw, len(CONTENT)), "ResponseMetadata": {"HTTPStatusCode": 200}},
            OBJECT,
        )
        opened = await store.open(KEY)
        pending = asyncio.create_task(anext(opened.stream()))
        try:
            assert await asyncio.to_thread(raw.started.wait, 3)
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
        finally:
            raw.released.set()
        assert await asyncio.to_thread(raw.finished.wait, 3)
        sdk.assert_no_pending_responses()
