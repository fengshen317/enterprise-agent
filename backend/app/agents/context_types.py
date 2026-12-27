"""可持久化摘要与未摘要消息的执行快照。"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True)
class ContextMessage:
    """保留序号以追踪摘要实际覆盖的完整问答轮次。"""

    sequence: int
    role: str
    content: str


@dataclass(frozen=True)
class ContextState:
    """领取运行时读取的摘要版本及其后的成功消息。"""

    run_id: UUID
    summary: str
    summary_through_sequence: int
    summary_version: int
    messages: list[ContextMessage]
    query: str | None = None
    images: tuple[tuple[str, bytes], ...] = ()
    browser_result_ready: bool = False
    direct_browser_target: str | None = None
    browser_workflow_active: bool = False
    work_started_at: datetime | None = None
    work_report_ready: bool = False
    regenerating: bool = False
