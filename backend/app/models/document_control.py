"""文控审批、发行和签收均绑定一个物理文件版本。"""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

type StoredRevisionStatus = Literal["review", "returned", "approved", "released", "superseded"]
type DocumentControlEventType = Literal[
    "submitted",
    "approved",
    "returned",
    "released",
    "replaced",
    "acknowledged",
    "reassigned",
    "resent",
    "waived",
    "reminded",
]


class DocumentControlRevision(Base):
    """送审后才持久化工作流，新上传版本隐含为草稿。"""

    __tablename__ = "document_control_revisions"
    __table_args__ = (
        CheckConstraint("status IN ('review', 'returned', 'approved', 'released', 'superseded')", name="status"),
        UniqueConstraint("document_id", "workspace_id", name="uq_document_control_revisions_document_workspace"),
        ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["knowledge_documents.id", "knowledge_documents.workspace_id"],
            name="fk_document_control_revisions_document",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["expected_current_id", "workspace_id"],
            ["knowledge_documents.id", "knowledge_documents.workspace_id"],
            name="fk_document_control_revisions_baseline",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "reviewer_id"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_revisions_reviewer",
        ),
        Index("ix_document_control_revisions_pending", "workspace_id", "reviewer_id", "status"),
    )

    document_id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column()
    reviewer_id: Mapped[UUID | None] = mapped_column()
    status: Mapped[StoredRevisionStatus] = mapped_column(String(16))
    comment: Mapped[str] = mapped_column(Text, default="", server_default="")
    expected_current_id: Mapped[UUID | None] = mapped_column()
    candidate_sha256: Mapped[str] = mapped_column(String(64))
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DocumentControlApprovalRun(Base):
    """每次送审独立保存模板快照，退回后重提不会覆盖上一轮节点和意见。"""

    __tablename__ = "document_control_approval_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('review', 'returned', 'approved', 'released', 'withdrawn', 'needs_reassignment')",
            name="status",
        ),
        UniqueConstraint("document_id", "round_number", name="uq_document_control_approval_run_round"),
        UniqueConstraint("id", "workspace_id", name="uq_document_control_approval_run_workspace"),
        ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["knowledge_documents.id", "knowledge_documents.workspace_id"],
            name="fk_document_control_approval_run_document",
            ondelete="CASCADE",
        ),
        Index("ix_document_control_approval_runs_document", "document_id", "round_number"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    document_id: Mapped[UUID] = mapped_column()
    workspace_id: Mapped[UUID] = mapped_column()
    round_number: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(24))
    template_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    current_node_index: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    state_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    expected_current_id: Mapped[UUID | None] = mapped_column()
    candidate_sha256: Mapped[str] = mapped_column(String(64))
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DocumentControlApprovalTask(Base):
    """节点中的每位审批人都有独立待办，满足会签与或签的逐人审计。"""

    __tablename__ = "document_control_approval_tasks"
    __table_args__ = (
        CheckConstraint("decision_mode IN ('all', 'any')", name="decision_mode"),
        CheckConstraint("status IN ('pending', 'approved', 'returned', 'closed')", name="status"),
        UniqueConstraint("run_id", "node_index", "assignee_id", name="uq_document_control_approval_task_assignee"),
        ForeignKeyConstraint(
            ["run_id", "workspace_id"],
            ["document_control_approval_runs.id", "document_control_approval_runs.workspace_id"],
            name="fk_document_control_approval_task_run",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "assignee_id"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_approval_task_member",
        ),
        Index("ix_document_control_approval_tasks_inbox", "workspace_id", "assignee_id", "status"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column()
    workspace_id: Mapped[UUID] = mapped_column()
    document_id: Mapped[UUID] = mapped_column()
    node_index: Mapped[int] = mapped_column(Integer)
    node_name: Mapped[str] = mapped_column(String(100))
    decision_mode: Mapped[str] = mapped_column(String(8))
    assignee_id: Mapped[UUID] = mapped_column()
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    comment: Mapped[str] = mapped_column(Text, default="", server_default="")
    assigned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DocumentControlApprovalReassignment(Base):
    """保留审批人改派的原任务、接收人、理由及操作者。"""

    __tablename__ = "document_control_approval_reassignments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "workspace_id"],
            ["document_control_approval_runs.id", "document_control_approval_runs.workspace_id"],
            name="fk_document_control_reassignment_run",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "actor_id"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_reassignment_actor",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "previous_assignee_id"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_reassignment_previous_member",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "new_assignee_id"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_reassignment_new_member",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column()
    workspace_id: Mapped[UUID] = mapped_column()
    task_id: Mapped[UUID] = mapped_column()
    actor_id: Mapped[UUID] = mapped_column()
    previous_assignee_id: Mapped[UUID] = mapped_column()
    new_assignee_id: Mapped[UUID] = mapped_column()
    reason: Mapped[str] = mapped_column(Text)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DocumentControlReleaseSchedule(Base):
    """预约发行的不可变收件人、原件摘要和基线快照。"""

    __tablename__ = "document_control_release_schedules"
    __table_args__ = (
        CheckConstraint("status IN ('queued', 'processing', 'released', 'failed', 'cancelled')", name="status"),
        ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["knowledge_documents.id", "knowledge_documents.workspace_id"],
            name="fk_document_control_schedule_document",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "requested_by"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_schedule_requester",
        ),
        Index("ix_document_control_schedule_due", "status", "scheduled_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    document_id: Mapped[UUID] = mapped_column()
    workspace_id: Mapped[UUID] = mapped_column()
    requested_by: Mapped[UUID] = mapped_column()
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16), default="queued", server_default="queued")
    recipient_ids: Mapped[list[str]] = mapped_column(JSONB)
    expected_current_id: Mapped[UUID | None] = mapped_column()
    candidate_sha256: Mapped[str] = mapped_column(String(64))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(64))


class DocumentControlIssue(Base):
    """发行和现行版本切换作为同一事务提交。"""

    __tablename__ = "document_control_issues"
    __table_args__ = (
        UniqueConstraint("id", "workspace_id", name="uq_document_control_issues_id_workspace"),
        ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["document_control_revisions.document_id", "document_control_revisions.workspace_id"],
            name="fk_document_control_issues_revision",
            ondelete="CASCADE",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    document_id: Mapped[UUID] = mapped_column()
    workspace_id: Mapped[UUID] = mapped_column()
    batch_number: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    batch_reason: Mapped[str | None] = mapped_column(Text)
    released_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DocumentControlReceipt(Base):
    """签收只能记入发行时指定的本人收件记录。"""

    __tablename__ = "document_control_receipts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["issue_id", "workspace_id"],
            ["document_control_issues.id", "document_control_issues.workspace_id"],
            name="fk_document_control_receipts_issue",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "user_id"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_receipts_member",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "waived_by"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_receipts_waiver_actor",
        ),
        Index("ix_document_control_receipts_inbox", "workspace_id", "user_id"),
    )

    issue_id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column()
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    waived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    waived_by: Mapped[UUID | None] = mapped_column()
    waiver_reason: Mapped[str | None] = mapped_column(Text)


class DocumentControlEvent(Base):
    """保存每次实际状态推进，重提不会覆盖此前的审批意见。"""

    __tablename__ = "document_control_events"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ("
            "'submitted', 'approved', 'returned', 'released', 'replaced', 'acknowledged', "
            "'reassigned', 'resent', 'waived', 'reminded')",
            name="event_type",
        ),
        ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["document_control_revisions.document_id", "document_control_revisions.workspace_id"],
            name="fk_document_control_events_revision",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "actor_id"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_events_actor",
        ),
        Index("ix_document_control_events_document", "document_id", "occurred_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    document_id: Mapped[UUID] = mapped_column()
    workspace_id: Mapped[UUID] = mapped_column()
    actor_id: Mapped[UUID] = mapped_column()
    event_type: Mapped[DocumentControlEventType] = mapped_column(String(16))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reviewer_id: Mapped[UUID | None] = mapped_column()
    expected_current_id: Mapped[UUID | None] = mapped_column()
    candidate_sha256: Mapped[str | None] = mapped_column(String(64))
    issue_id: Mapped[UUID | None] = mapped_column()
    comment: Mapped[str | None] = mapped_column(Text)


class DocumentControlReminder(Base):
    """将催办作为本人可读的站内待办保存，并为限频提供持久时间戳。"""

    __tablename__ = "document_control_reminders"
    __table_args__ = (
        ForeignKeyConstraint(
            ["task_id"],
            ["document_control_approval_tasks.id"],
            name="fk_document_control_reminder_task",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "sender_id"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_reminder_sender",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "recipient_id"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_reminder_recipient",
        ),
        Index("ix_document_control_reminders_inbox", "workspace_id", "recipient_id", "read_at"),
        Index("ix_document_control_reminders_task", "task_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    task_id: Mapped[UUID] = mapped_column()
    workspace_id: Mapped[UUID] = mapped_column()
    document_id: Mapped[UUID] = mapped_column()
    sender_id: Mapped[UUID] = mapped_column()
    recipient_id: Mapped[UUID] = mapped_column()
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
