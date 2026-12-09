"""文控工作流的请求与响应契约。"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.document_control import StoredRevisionStatus

type RevisionStatus = Literal["draft", StoredRevisionStatus]
type ReviewDecision = Literal["approve", "return"]


class DocumentControlSubmit(BaseModel):
    """管理者指定一位独立审核人。"""

    model_config = ConfigDict(extra="forbid")
    reviewer_id: UUID


class DocumentControlDecision(BaseModel):
    """记录审核结论及意见。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    decision: ReviewDecision
    comment: str = Field(default="", max_length=1000)


class DocumentControlRelease(BaseModel):
    """在现行版切换时向指定成员发行。"""

    model_config = ConfigDict(extra="forbid")
    recipient_ids: list[UUID] = Field(min_length=1)


class DocumentControlAcknowledgment(BaseModel):
    """签收身份由会话确定。"""

    model_config = ConfigDict(extra="forbid")


class DocumentControlMember(BaseModel):
    """文控界面所需的成员最小信息。"""

    user_id: UUID
    display_name: str


class DocumentControlRecipient(DocumentControlMember):
    """发行收件人与其本人签收时间。"""

    acknowledged_at: datetime | None


class DocumentControlRevisionView(BaseModel):
    """物理版本的发布状态和审核上下文。"""

    document_id: UUID
    status: RevisionStatus
    reviewer_id: UUID | None = None
    reviewer_name: str | None = None
    comment: str = ""
    expected_current_id: UUID | None = None
    ineligible_reviewer_ids: list[UUID] = Field(default_factory=list)
    can_submit: bool = False
    can_reassign: bool = False
    submitted_at: datetime | None = None
    decided_at: datetime | None = None


class DocumentControlIssueView(BaseModel):
    """物理版本的发行及当前身份有权查看的签收明细。"""

    id: UUID
    document_id: UUID
    released_at: datetime
    recipients: list[DocumentControlRecipient]


class DocumentControlWorkflow(BaseModel):
    """单库工作流视图。"""

    revisions: list[DocumentControlRevisionView]
    members: list[DocumentControlMember]
    reviewers: list[DocumentControlMember] = Field(default_factory=list)
    issues: list[DocumentControlIssueView]


class DocumentControlEventView(BaseModel):
    """管理者可查看的单库文控操作记录。"""

    id: UUID
    document_id: UUID
    document_name: str
    version_number: int
    actor_name: str
    event_type: str
    occurred_at: datetime
    comment: str | None = None


class DocumentControlActivityView(BaseModel):
    """裁剪后的文控、授权与索引统一管理时间线。"""

    id: UUID
    category: Literal["control", "permission", "index"]
    document_id: UUID | None = None
    subject: str
    actor_name: str
    event_type: str
    occurred_at: datetime
    comment: str | None = None


class DocumentControlReviewTask(BaseModel):
    """当前用户的一条审核任务。"""

    document_id: UUID
    kb_id: UUID
    name: str
    version_number: int
    expected_current_id: UUID | None


class DocumentControlReceiptTask(BaseModel):
    """当前用户的一条现行版收文任务。"""

    issue_id: UUID
    document_id: UUID
    kb_id: UUID
    name: str
    version_number: int
    acknowledged_at: datetime | None


class DocumentControlInbox(BaseModel):
    """跨当前空间受控库的审核与签收待办。"""

    reviews: list[DocumentControlReviewTask]
    receipts: list[DocumentControlReceiptTask]
