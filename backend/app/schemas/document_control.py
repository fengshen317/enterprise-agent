"""文控工作流的请求与响应契约。"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.document_control import StoredRevisionStatus

type RevisionStatus = Literal["draft", StoredRevisionStatus]
type ReviewDecision = Literal["approve", "return"]


class DocumentControlApprovalNodeInput(BaseModel):
    """一个顺序审批节点及其会签/或签成员快照来源。"""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    decision_mode: Literal["all", "any"] = "all"
    reviewer_ids: list[UUID] = Field(min_length=1, max_length=50)
    due_hours: int | None = Field(default=None, ge=1, le=720)

    @model_validator(mode="after")
    def unique_reviewers(self) -> "DocumentControlApprovalNodeInput":
        """同一节点不创建重复待办。"""
        if len(set(self.reviewer_ids)) != len(self.reviewer_ids):
            raise ValueError("同一审批节点不能重复指定审批人")
        return self


class DocumentControlSettings(BaseModel):
    """受控库的发布方式、节点模板和签收规则。"""

    model_config = ConfigDict(extra="forbid")
    publish_mode: Literal["direct", "approval"] = "approval"
    nodes: list[DocumentControlApprovalNodeInput] = Field(default_factory=list, max_length=8)
    release_mode: Literal["manual", "after_approval"] = "manual"
    allow_scheduled_release: bool = True
    require_publisher_distinct: bool = True
    require_acknowledgment: bool = False
    auto_release_actor_id: UUID | None = None
    auto_release_recipient_ids: list[UUID] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def valid_mode(self) -> "DocumentControlSettings":
        """审批发布必须有节点；直接发布不保留无效审批模板。"""
        if self.publish_mode == "approval" and not self.nodes:
            raise ValueError("审批发布至少需要一个审批节点")
        if self.publish_mode == "direct" and self.nodes:
            raise ValueError("直接发布模式不能配置审批节点")
        if self.release_mode == "after_approval" and self.publish_mode != "approval":
            raise ValueError("批准后自动发布仅适用于审批发布模式")
        if (
            self.release_mode == "after_approval"
            and self.require_acknowledgment
            and not self.auto_release_recipient_ids
        ):
            raise ValueError("自动发布且要求签收时必须配置签收对象")
        if len(set(self.auto_release_recipient_ids)) != len(self.auto_release_recipient_ids):
            raise ValueError("自动发布签收对象不能重复")
        return self


class DocumentControlSettingsUpdate(DocumentControlSettings):
    """保存模板时携带读取到的版本，拒绝静默覆盖并发修改。"""

    expected_config_version: int = Field(ge=0)


class DocumentControlSubmit(BaseModel):
    """提交工作稿；显式审批人仅用于未配置模板的旧客户端兼容。"""

    model_config = ConfigDict(extra="forbid")
    reviewer_id: UUID | None = None


class DocumentControlDecision(BaseModel):
    """记录审核结论及意见。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    decision: ReviewDecision
    comment: str = Field(default="", max_length=1000)
    expected_state_version: int | None = Field(default=None, ge=1)


class DocumentControlReassignment(BaseModel):
    """将当前待办改派给有效成员，并要求调用方带回最新流程版本。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    assignee_id: UUID
    reason: str = Field(min_length=1, max_length=1000)
    expected_state_version: int = Field(ge=1)


class DocumentControlRelease(BaseModel):
    """在现行版切换时向指定成员发行；签收按库策略可选。"""

    model_config = ConfigDict(extra="forbid")
    recipient_ids: list[UUID] = Field(default_factory=list, max_length=50)
    scheduled_at: datetime | None = None

    @model_validator(mode="after")
    def unique_recipients(self) -> "DocumentControlRelease":
        """拒绝重复收件，避免前端错误计数和重复签收行。"""
        if len(set(self.recipient_ids)) != len(self.recipient_ids):
            raise ValueError("签收对象不能重复")
        return self


class DocumentControlResend(BaseModel):
    """追加发行一批新收件人，不修改旧批次名单。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    recipient_ids: list[UUID] = Field(min_length=1, max_length=50)
    reason: str = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def unique_recipients(self) -> "DocumentControlResend":
        """拒绝重复补发目标，保持批次计数和签收人数准确。"""
        if len(set(self.recipient_ids)) != len(self.recipient_ids):
            raise ValueError("补发对象不能重复")
        return self


class DocumentControlWaiver(BaseModel):
    """由有发布权限者记录指定成员免签及原因。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    user_id: UUID
    reason: str = Field(min_length=1, max_length=1000)


class DocumentControlReminderCreate(BaseModel):
    """对当前节点审批人发送限频催办。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    task_id: UUID
    reason: str = Field(min_length=1, max_length=500)


class DocumentControlReminderTask(BaseModel):
    """当前用户收到的一条催办通知。"""

    id: UUID
    task_id: UUID
    document_id: UUID
    kb_id: UUID
    name: str
    version_number: int
    expected_current_id: UUID | None
    sender_name: str
    reason: str
    created_at: datetime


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
    waived_at: datetime | None = None
    waiver_reason: str | None = None
    waived_by_name: str | None = None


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
    state_version: int | None = None
    scheduled_release_at: datetime | None = None
    scheduled_release_status: Literal["queued", "processing", "released", "failed", "cancelled"] | None = None
    scheduled_release_error: str | None = None
    submitted_at: datetime | None = None
    decided_at: datetime | None = None
    approval_round: int | None = None
    current_node_index: int | None = None
    current_node_name: str | None = None
    current_assignees: list["DocumentControlMember"] = Field(default_factory=list)
    approval_nodes: list["DocumentControlApprovalNodeView"] = Field(default_factory=list)


class DocumentControlApprovalTaskView(BaseModel):
    """节点内单人的办理状态；意见按流程参与范围裁剪。"""

    task_id: UUID | None = None
    user_id: UUID
    display_name: str
    eligible: bool = True
    status: Literal["pending", "approved", "returned", "closed"]
    comment: str | None = None
    assigned_at: datetime | None = None
    due_at: datetime | None = None
    decided_at: datetime | None = None


class DocumentControlApprovalNodeView(BaseModel):
    """流程节点的办理人、顺序、期限和状态。"""

    index: int
    name: str
    decision_mode: Literal["all", "any"]
    status: Literal["completed", "current", "future", "returned", "needs_reassignment"]
    entered_at: datetime | None = None
    due_at: datetime | None = None
    tasks: list[DocumentControlApprovalTaskView] = Field(default_factory=list)


DocumentControlRevisionView.model_rebuild()


class DocumentControlIssueView(BaseModel):
    """物理版本的发行及当前身份有权查看的签收明细。"""

    id: UUID
    document_id: UUID
    released_at: datetime
    batch_number: int = 1
    batch_reason: str | None = None
    recipients: list[DocumentControlRecipient]


class DocumentControlWorkflow(BaseModel):
    """单库工作流状态及有权限时可见的流程设置。"""

    revisions: list[DocumentControlRevisionView]
    members: list[DocumentControlMember]
    reviewers: list[DocumentControlMember] = Field(default_factory=list)
    issues: list[DocumentControlIssueView]
    settings: DocumentControlSettings | None = None
    settings_version: int = 0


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


class DocumentTimelineEntry(DocumentControlEventView):
    """单一文件版本上的操作，旧事件没有节点快照时保留空值。"""

    approval_round: int | None = None
    node_name: str | None = None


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
    reminders: list[DocumentControlReminderTask] = Field(default_factory=list)
