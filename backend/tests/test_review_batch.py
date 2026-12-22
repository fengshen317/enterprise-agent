"""验证精细复核的顺序、熔断、恢复与来源隔离。"""

from pathlib import Path
from threading import Barrier, Lock

import pytest
from PIL import Image

from app.core.errors import ApplicationError
from app.services import knowledge_parsing as parsing
from app.services.image_understanding import ImagePolicy, ImageRuntime, Transcription
from app.services.knowledge_review import ReviewQueue
from app.services.knowledge_review_batch import ReviewSession
from app.services.model_discovery import MediaDraft


def _queue(folder: Path, count: int, model: str = "vl") -> ReviewQueue:
    """构建顺序稳定的不同图片。"""
    draft = MediaDraft(kind="多模态", model=model, url="https://example.org/v1", api_key="private-test-value")
    queue = ReviewQueue(folder, ImageRuntime(policy=ImagePolicy(mode="precise"), multimodal=draft))
    for index in range(count):
        source = folder / f"source-{index}.png"
        Image.new("RGB", (240, 180), (42, index, 88)).save(source)
        assert queue.add(str(index), source, "短", True, f"图{index}")
    return queue


def _read(queue: ReviewQueue, session: ReviewSession) -> list[str]:
    """每张图独立引用且始终按原件顺序输出。"""
    commands = parsing._OcrCommands("", "", "", queue.runtime, queue=queue, reviews=session)
    slots = (parsing._ReviewSlot(ticket, {"kind": "pdf", "page": int(ticket.key) + 1},
                                 [parsing.ParsedKnowledgeChunk("保底", [])]) for ticket in queue.items.values())
    return [chunk.text for chunk in parsing._ordered_chunks(slots, commands)]


def test_preview_deadline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """超出试解析预算后不得再发送图片，仍返回本地识别结果。"""
    def unexpected(*args: object) -> Transcription:
        """若发起视觉调用，立即让测试失败。"""
        pytest.fail("超时后不应启动新批次")

    monkeypatch.setattr(parsing, "understand", unexpected)
    session = ReviewSession(deadline=0)
    assert _read(_queue(tmp_path, 3), session) == ["保底"] * 3
    assert session.stopped == 3


def test_smart_review_concurrent_and_deadline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """智能模式并发处理不同图片，每次请求均受文档剩余时限约束。"""
    from time import monotonic

    queue = _queue(tmp_path, 4)
    queue.runtime.policy = ImagePolicy(mode="smart")
    end = monotonic() + 20
    barrier = Barrier(2, timeout=4)
    calls: list[str] = []

    def read(image: Path, policy: ImagePolicy, model: MediaDraft, deadline: float, context: str) -> Transcription:
        """前两张慢图也不能阻塞其他图片启动。"""
        assert monotonic() < deadline <= end
        calls.append(context)
        barrier.wait()
        return Transcription(text="已复核" + context)

    monkeypatch.setattr(parsing, "understand", read)
    session = ReviewSession(deadline=end)
    assert _read(queue, session) == ["已复核图" + str(i) for i in range(4)]
    assert len(calls) == 4


def test_retry_does_not_extend_document_deadline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """不足一次有效请求的剩余时间不允许启动重试。"""
    from time import monotonic

    queue = _queue(tmp_path, 1)
    calls = []
    end = monotonic() + 6

    def read(ticket: object, model: MediaDraft, deadline: float) -> Transcription:
        """首次请求耗尽后续预算。"""
        calls.append(deadline)
        session.deadline = monotonic()
        raise ApplicationError("MODEL_TIMEOUT", "超时", 504)

    session = ReviewSession(deadline=end)
    session.run(list(queue.items.values()), queue.runtime, read)
    assert calls == [end]
    assert session.failed == 1 and session.retries == 0


def test_batch_resume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """部分完成后重启，只请求未完成的图，切换模型后不能复用。"""
    barrier = Barrier(2, timeout=4)
    calls: list[str] = []
    saved: dict[str, object] = {}

    def record(image: Path, policy: ImagePolicy, model: MediaDraft, deadline: float, context: str) -> Transcription:
        """第一批必须真正并发。"""
        calls.append(context)
        if len(calls) <= 2:
            barrier.wait()
        return Transcription(text="已复核" + context)

    def interrupted(done: int, total: int, cache: dict[str, object]) -> None:
        """仅持久化成功结果后模拟中断。"""
        saved.update(cache)
        if done:
            assert 0 < done < total == 6
            raise InterruptedError

    monkeypatch.setattr(parsing, "understand", record)
    with pytest.raises(InterruptedError):
        _read(_queue(tmp_path, 6), ReviewSession(on_batch=interrupted))
    assert "private-test" not in str(saved) and "example.org" not in str(saved)
    session = ReviewSession(saved)
    assert _read(_queue(tmp_path, 6), session) == ["已复核图" + str(i) for i in range(6)]
    assert len(calls) == 6 and 0 < session.reused < 6
    _read(_queue(tmp_path, 6, "vl2"), ReviewSession(saved))
    assert len(calls) == 12

def test_retry_and_auth_breaker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """限流只重试一次，认证错误不重试且不写缓存。"""
    lock = Lock()
    calls: list[str] = []

    def unreliable(image: Path, policy: ImagePolicy, model: MediaDraft, deadline: float, context: str) -> Transcription:
        """模拟同一网关的限流与认证失败。"""
        with lock:
            calls.append(context)
            if model.model == "bad":
                raise ApplicationError("MODEL_AUTH_DENIED", "认证失败", 422)
            if calls.count(context) == 1:
                raise ApplicationError("MODEL_RATE_LIMITED", "限流", 503)
        return Transcription(text="成功")

    monkeypatch.setattr(parsing, "understand", unreliable)
    session = ReviewSession()
    assert _read(_queue(tmp_path, 2), session) == ["成功"] * 2
    assert session.retries == 2 and len(calls) == 4
    calls.clear()
    queue = _queue(tmp_path, 8, "bad")
    session = ReviewSession()
    assert _read(queue, session) == ["保底"] * 8
    assert session.retries == 0 and 0 < len(calls) <= 2 and not session.cache
    assert queue.runtime.auth_warning == "认证失败"


def test_corrupt_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """缓存结构异常视为未命中，绝不覆盖本地位置。"""
    monkeypatch.setattr(parsing, "understand", lambda *_: Transcription(text="安全转录"))
    first = ReviewSession()
    _read(_queue(tmp_path, 1), first)
    for key in list(first.cache):
        first.cache[key] = {"page": 80, "result": {"text": "未校验"}}
    again = ReviewSession(first.cache)
    assert _read(_queue(tmp_path, 1), again) == ["安全转录"]
    assert again.reused == 0


def test_new_model_replaces_full_checkpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """更换模型后旧结果不应占满容量，下一次仍能从新模型断点继续。"""
    monkeypatch.setattr("app.services.knowledge_review_batch._MAX_ENTRIES", 1)
    monkeypatch.setattr(parsing, "understand", lambda *a: Transcription(text="来自" + a[2].model))
    first = ReviewSession()
    _read(_queue(tmp_path, 1), first)
    changed = ReviewSession(first.cache)
    assert _read(_queue(tmp_path, 1, "vl2"), changed) == ["来自vl2"]
    replay = ReviewSession(changed.cache)
    assert _read(_queue(tmp_path, 1, "vl2"), replay) == ["来自vl2"]
    assert replay.reused == 1
