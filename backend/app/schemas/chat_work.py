"""问答任务时间线及待处理接口。"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

WorkStatus = Literal[
    "running", "waiting_login", "waiting_input", "waiting_browser", "retryable", "blocked", "completed", "cancelled"
]
StepStatus = Literal["completed", "running", "waiting", "failed", "cancelled"]


class WorkFact(BaseModel):
    """来源中可安全展示的一项事实。"""

    label: str
    value: str


class WorkStep(BaseModel):
    """保留步骤及其真实回执，供刷新和任务接续恢复。"""

    id: str
    title: str
    status: StepStatus
    detail: str | None = None
    source_url: str | None = None
    facts: list[WorkFact] = Field(default_factory=list)
    reason: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class WorkView(BaseModel):
    """跨多轮问答的同一任务。"""

    id: UUID
    conversation_id: UUID
    run_id: UUID
    title: str
    status: WorkStatus
    reason: str | None
    updated_at: datetime
    steps: list[WorkStep]


class WorkRetry(BaseModel):
    """重试绑定到用户看到的失败尝试。"""

    run_id: UUID
