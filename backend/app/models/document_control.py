"""文控审批、发行和签收均绑定一个物理文件版本。"""

from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

type StoredRevisionStatus = Literal["review", "returned", "approved", "released", "superseded"]
type DocumentControlEventType = Literal["submitted", "approved", "returned", "released", "replaced", "acknowledged"]


class DocumentControlRevision(Base):
    """送审后才持久化工作流，新上传版本隐含为草稿。"""

    __tablename__ = "document_control_revisions"
    __table_args__ = (
        CheckConstraint("status IN ('review', 'returned', 'approved', 'released', 'superseded')", name="status"),
        UniqueConstraint("document_id", "workspace_id", name="uq_document_control_revisions_document_workspace"),
        ForeignKeyConstraint(
            ["document_id", "workspace_id"], ["knowledge_documents.id", "knowledge_documents.workspace_id"],
            name="fk_document_control_revisions_document", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["expected_current_id", "workspace_id"], ["knowledge_documents.id", "knowledge_documents.workspace_id"],
            name="fk_document_control_revisions_baseline",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "reviewer_id"], ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_revisions_reviewer",
        ),
        Index("ix_document_control_revisions_pending", "workspace_id", "reviewer_id", "status"),
    )

    document_id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column()
    reviewer_id: Mapped[UUID] = mapped_column()
    status: Mapped[StoredRevisionStatus] = mapped_column(String(16))
    comment: Mapped[str] = mapped_column(Text, default="", server_default="")
    expected_current_id: Mapped[UUID | None] = mapped_column()
    candidate_sha256: Mapped[str] = mapped_column(String(64))
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DocumentControlIssue(Base):
    """发行和现行版本切换作为同一事务提交。"""

    __tablename__ = "document_control_issues"
    __table_args__ = (
        UniqueConstraint("document_id", name="uq_document_control_issues_document"),
        UniqueConstraint("id", "workspace_id", name="uq_document_control_issues_id_workspace"),
        ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["document_control_revisions.document_id", "document_control_revisions.workspace_id"],
            name="fk_document_control_issues_revision", ondelete="CASCADE",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    document_id: Mapped[UUID] = mapped_column()
    workspace_id: Mapped[UUID] = mapped_column()
    released_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DocumentControlReceipt(Base):
    """签收只能记入发行时指定的本人收件记录。"""

    __tablename__ = "document_control_receipts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["issue_id", "workspace_id"], ["document_control_issues.id", "document_control_issues.workspace_id"],
            name="fk_document_control_receipts_issue", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "user_id"], ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_receipts_member",
        ),
        Index("ix_document_control_receipts_inbox", "workspace_id", "user_id"),
    )

    issue_id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column()
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DocumentControlEvent(Base):
    """保存每次实际状态推进，重提不会覆盖此前的审批意见。"""

    __tablename__ = "document_control_events"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ('submitted', 'approved', 'returned', 'released', 'replaced', 'acknowledged')",
            name="event_type",
        ),
        ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["document_control_revisions.document_id", "document_control_revisions.workspace_id"],
            name="fk_document_control_events_revision", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "actor_id"], ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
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
