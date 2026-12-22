"""原生解析线程内的小批量视觉复核，候选顺序与原文顺序相互独立。"""

import hashlib
import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from threading import Event
from time import monotonic

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.errors import ApplicationError
from app.services.image_understanding import ImageRuntime, Transcription
from app.services.knowledge_review import Ticket
from app.services.knowledge_visual import VisualParsingError
from app.services.model_discovery import MediaDraft

# 服务商共享一个企业额度。每张图至多再试一次，持续故障时停止本轮外发。
_WIDTH = 2
_MAX_FAILURES = 4
_ITEM_TIMEOUT = 50
_RETRY_DELAY = 1.0
_MIN_REQUEST_SECONDS = 5.0
_SMART_RETRY_MAX_ELAPSED = 8.0
_MAX_CACHE_BYTES = 2 * 1024 * 1024
_MAX_ENTRY_BYTES = 128 * 1024
_MAX_ENTRIES = 256
_CACHE_VERSION = "review-v3"
_RETRYABLE = {"MODEL_TIMEOUT", "MODEL_RATE_LIMITED", "MODEL_NETWORK_ERROR", "MODEL_SERVER_ERROR"}

ReadImage = Callable[[Ticket, MediaDraft, float], Transcription]
BatchCallback = Callable[[int, int, dict[str, object]], None]


class _Reading(BaseModel):
    """只缓存通过解析器校验的文字，不缓存凭据、原图、文档位置或模型连接。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    result: Transcription
    nodes: list[list[str]]
    annotations: list[str]
    panel_notes: list[str] = Field(default_factory=list)
    table: list[list[str]]
    fragments: list[str]

    def matches(self, ticket: Ticket) -> bool:
        """断点数据必须仍符合当前分区的形状。"""
        if not (self.result.text.strip() or self.result.description.strip() or self.result.relations()):
            return False
        if [len(n) for n in self.nodes] != [len(p.nodes) for p in ticket.panels]:
            return False
        if any(not all(row) for row in self.nodes):
            return False
        if len(self.annotations) != len(ticket.panels):
            return False
        if len(self.panel_notes) != len(ticket.panels):
            return False
        if len(self.fragments) != len(ticket.marks):
            return False
        if grid := ticket.grid:
            return len(self.table) == grid.rows and all(len(row) == grid.columns for row in self.table)
        return not self.table


def _size(value: object) -> int:
    """使用真实 UTF-8 字节数控制单文档预算。"""
    return len(json.dumps(value, ensure_ascii=False).encode())


def _key(ticket: Ticket, model: MediaDraft, runtime: ImageRuntime) -> str:
    """只在同一文档中复用完全相同的可见图、提示上下文、策略和模型。"""
    digest = hashlib.sha256(ticket.path.read_bytes())
    spec = [_CACHE_VERSION, runtime.policy.model_dump(), model.url, model.model, model.kind,
            ticket.context, ticket.mixed, ticket.panels, ticket.marks, ticket.grid, ticket.reason]
    digest.update(json.dumps(spec, sort_keys=True, ensure_ascii=False).encode())
    return digest.hexdigest()


@dataclass
class _Outcome:
    """工作线程只修改自己的票据，由协调线程统一处理错误、缓存和计数。"""

    success: bool
    retries: int = 0
    error: ApplicationError | None = None


@dataclass
class ReviewSession:
    """由当前索引任务持有，在原生工作进程和解析线程间传递可续跑的批次。"""

    cache: dict[str, object] = field(default_factory=dict)
    on_batch: BatchCallback | None = None
    cancelled: Event = field(default_factory=Event)
    reused: int = 0
    retries: int = 0
    failed: int = 0
    stopped: int = 0
    deadline: float | None = None
    budget_reached: bool = False
    error_counts: dict[str, int] = field(default_factory=dict)
    _bytes: int = 0

    def __post_init__(self) -> None:
        """上次中断的缓存不应超过当前预算。"""
        if len(self.cache) > _MAX_ENTRIES or _size(self.cache) > _MAX_CACHE_BYTES:
            self.cache = {}
        self._bytes = _size(self.cache)

    def restore(self, ticket: Ticket, ref: str, model: MediaDraft) -> bool:
        """按当前原件重新计算原图和坐标，仅复用转录。"""
        if ref not in self.cache:
            return False
        try:
            reading = _Reading.model_validate(self.cache[ref])
        except ValidationError:
            return False
        if not reading.matches(ticket):
            return False
        ticket.model = model.model
        ticket.result = reading.result
        ticket.nodes = reading.nodes
        ticket.annotations = reading.annotations
        ticket.panel_notes = reading.panel_notes
        ticket.fragments = reading.fragments
        ticket.table = reading.table
        self.reused += 1
        return True

    def save(self, ticket: Ticket, ref: str) -> None:
        """失败的、超限的结果不缓存，重新解析时可以再次尝试。"""
        if not ticket.model or len(self.cache) >= _MAX_ENTRIES:
            return
        reading = _Reading(result=ticket.result, nodes=ticket.nodes, annotations=ticket.annotations,
                           panel_notes=ticket.panel_notes, fragments=ticket.fragments, table=ticket.table)
        value = reading.model_dump(mode="json")
        size = _size({ref: value})
        if size <= _MAX_ENTRY_BYTES and self._bytes + size <= _MAX_CACHE_BYTES and reading.matches(ticket):
            self._bytes += size
            self.cache[ref] = value

    def report(self, done: int, total: int) -> None:
        """未确认租约前不得继续调用计费服务。"""
        if self.cancelled.is_set():
            raise InterruptedError("视觉复核已停止")
        if self.on_batch:
            self.on_batch(done, total, self.cache)

    def _read(self, ticket: Ticket, model: MediaDraft, read: ReadImage, *, smart: bool = False) -> _Outcome:
        """临时网络故障限次退避，防止格式或权限错误被反复计费。"""
        retries = 0
        while not self.cancelled.is_set():
            started = monotonic()
            deadline = min(started + _ITEM_TIMEOUT, self.deadline or float("inf"))
            if deadline - started < _MIN_REQUEST_SECONDS:
                return _Outcome(False, retries, ApplicationError("MODEL_TIMEOUT", "视觉复核剩余时间不足", 504))
            try:
                result = read(ticket, model, deadline)
                if not (result.text.strip() or result.description.strip() or result.relations()):
                    return _Outcome(False, retries)
                ticket.result, ticket.model = result, model.model
                return _Outcome(True, retries)
            except ApplicationError as exc:
                if retries or exc.code not in _RETRYABLE:
                    return _Outcome(False, retries, exc)
                if self.deadline is not None and self.deadline - monotonic() < _MIN_REQUEST_SECONDS + _RETRY_DELAY:
                    return _Outcome(False, retries, exc)
                # 智能模式优先覆盖更多候选，一次长耗时失败不再立即占用下一批的时间。
                if smart and monotonic() - started >= _SMART_RETRY_MAX_ELAPSED:
                    return _Outcome(False, retries, exc)
                retries += 1
                self.cancelled.wait(_RETRY_DELAY)
            except VisualParsingError:
                return _Outcome(False, retries)
        raise InterruptedError("视觉复核已停止")

    def run(self, items: list[Ticket], runtime: ImageRuntime, read: ReadImage) -> None:
        """先复用断点再按优先级分批执行，批末有序归并且仅在协调线程写库。"""
        pending: list[tuple[Ticket, MediaDraft, str]] = []
        failures: dict[tuple[str, str], int] = {}
        restored: set[str] = set()
        for ticket in items:
            model = runtime.choose(ticket.text, ticket.mixed, ticket.context, table_detected=bool(ticket.grid),
                                   diagram_detected=bool(ticket.panels))
            if not model:
                self.stopped += 1
                continue
            ref = _key(ticket, model, runtime)
            if self.restore(ticket, ref, model):
                restored.add(ref)
            else:
                pending.append((ticket, model, ref))
        if not self.stopped:
            # 全部角色可用时淘汰旧模型和无效断点，避免把新批次挤出缓存预算。
            self.cache = {ref: self.cache[ref] for ref in restored}
            self._bytes = _size(self.cache)
        total = len(items)
        self.report(total - len(pending), total)
        with ThreadPoolExecutor(max_workers=_WIDTH, thread_name_prefix="image-review") as pool:
            for start in range(0, len(pending), _WIDTH):
                if self.cancelled.is_set() or (
                    self.deadline is not None and self.deadline - monotonic() < _MIN_REQUEST_SECONDS
                ):
                    self.budget_reached = not self.cancelled.is_set()
                    self.stopped += len(pending) - start
                    break
                batch = pending[start:start + _WIDTH]
                jobs = []
                for ticket, model, ref in batch:
                    service = model.url, model.model
                    if failures.get(service, 0) >= _MAX_FAILURES:
                        self.stopped += 1
                        continue
                    jobs.append((ticket, ref, service, pool.submit(
                        self._read, ticket, model, read, smart=runtime.policy.mode != "precise"
                    )))
                for ticket, ref, service, job in jobs:
                    outcome = job.result()
                    self.retries += outcome.retries
                    if outcome.success:
                        self.save(ticket, ref)
                        if failures.get(service, 0) < _MAX_FAILURES:
                            failures.pop(service, None)
                        continue
                    self.failed += 1
                    if outcome.error:
                        self.error_counts[outcome.error.code] = self.error_counts.get(outcome.error.code, 0) + 1
                        runtime.auth_warning = str(outcome.error)
                        if outcome.error.code not in _RETRYABLE:
                            failures[service] = _MAX_FAILURES
                        else:
                            failures[service] = failures.get(service, 0) + 1
                    else:
                        self.error_counts["INVALID_RESPONSE"] = self.error_counts.get("INVALID_RESPONSE", 0) + 1
                        failures[service] = failures.get(service, 0) + 1
                if jobs:
                    self.report(total - len(pending) + start + len(batch), total)
