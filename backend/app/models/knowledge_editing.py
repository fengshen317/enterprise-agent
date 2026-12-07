"""在线工作稿和由编辑服务确认的保存记录。"""

from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Index, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

type DraftStatus = Literal["editing", "finalizing", "frozen", "failed"]
type CheckpointKind = Literal["initial", "intermediate", "final"]


class KnowledgeEditDraft(Base):
    """工作稿对象独立于待审和已发布的原件。"""

    __tablename__ = "knowledge_edit_drafts"
    __table_args__ = (
        CheckConstraint("status IN ('editing','finalizing','frozen','failed')", name="status"),
        CheckConstraint("epoch > 0", name="epoch_positive"),
        ForeignKeyConstraint(
            ["kb_id", "workspace_id"], ["knowledge_bases.id", "knowledge_bases.workspace_id"],
            name="fk_knowledge_edit_drafts_library", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["folder_id", "kb_id", "workspace_id"],
            ["knowledge_folders.id", "knowledge_folders.kb_id", "knowledge_folders.workspace_id"],
            name="fk_knowledge_edit_drafts_folder", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "owner_user_id"], ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_knowledge_edit_drafts_owner",
        ),
        Index("ix_knowledge_edit_drafts_library", "workspace_id", "kb_id", "updated_at"),
        Index(
            "uq_knowledge_edit_drafts_active_root", "kb_id", "root_document_id", unique=True,
            postgresql_where=text("root_document_id IS NOT NULL AND status <> 'frozen'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column()
    kb_id: Mapped[UUID] = mapped_column()
    folder_id: Mapped[UUID | None] = mapped_column()
    owner_user_id: Mapped[UUID] = mapped_column()
    root_document_id: Mapped[UUID | None] = mapped_column()
    base_document_id: Mapped[UUID | None] = mapped_column()
    source_document_id: Mapped[UUID | None] = mapped_column()
    document_id: Mapped[UUID | None] = mapped_column()
    name: Mapped[str] = mapped_column(String(255))
    status: Mapped[DraftStatus] = mapped_column(String(16))
    epoch: Mapped[int] = mapped_column(default=1)
    office_open: Mapped[bool] = mapped_column(default=False)
    collaborator_ids: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    participant_ids: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    epoch_participant_ids: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    checkpoint_key: Mapped[str] = mapped_column(String(512))
    checkpoint_sha256: Mapped[str] = mapped_column(String(64))
    change_summary: Mapped[str] = mapped_column(Text, default="", server_default="")
    error: Mapped[str] = mapped_column(Text, default="", server_default="")
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    freeze_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class KnowledgeEditCheckpoint(Base):
    """按编辑代次和内容识别可重复送达的保存通知。"""

    __tablename__ = "knowledge_edit_checkpoints"
    __table_args__ = (
        ForeignKeyConstraint(
            ["draft_id"], ["knowledge_edit_drafts.id"], name="fk_knowledge_edit_checkpoints_draft", ondelete="CASCADE",
        ),
        UniqueConstraint("draft_id", "epoch", "sha256", "kind", name="uq_knowledge_edit_checkpoints_content"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    draft_id: Mapped[UUID] = mapped_column()
    epoch: Mapped[int] = mapped_column()
    kind: Mapped[CheckpointKind] = mapped_column(String(16))
    object_key: Mapped[str] = mapped_column(String(512))
    sha256: Mapped[str] = mapped_column(String(64))
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
