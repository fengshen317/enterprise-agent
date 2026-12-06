"""保存在线工作稿和编辑确认记录。"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "0043_knowledge_editing"
down_revision: str = "0042_knowledge_permissions"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """在版本链旁建立独立的编辑工作稿。"""
    op.create_table(
        "knowledge_edit_drafts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("kb_id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("root_document_id", sa.Uuid()),
        sa.Column("base_document_id", sa.Uuid()),
        sa.Column("source_document_id", sa.Uuid()),
        sa.Column("document_id", sa.Uuid()),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("office_open", sa.Boolean(), nullable=False),
        sa.Column("collaborator_ids", JSONB(), nullable=False, server_default="[]"),
        sa.Column("participant_ids", JSONB(), nullable=False, server_default="[]"),
        sa.Column("epoch_participant_ids", JSONB(), nullable=False, server_default="[]"),
        sa.Column("checkpoint_key", sa.String(512), nullable=False),
        sa.Column("checkpoint_sha256", sa.String(64), nullable=False),
        sa.Column("change_summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("error", sa.Text(), nullable=False, server_default=""),
        sa.Column("saved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("freeze_requested_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('editing','finalizing','frozen','failed')", name=op.f("ck_knowledge_edit_drafts_status"),
        ),
        sa.CheckConstraint("epoch > 0", name=op.f("ck_knowledge_edit_drafts_epoch_positive")),
        sa.ForeignKeyConstraint(
            ["kb_id", "workspace_id"], ["knowledge_bases.id", "knowledge_bases.workspace_id"],
            name="fk_knowledge_edit_drafts_library", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "owner_user_id"], ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_knowledge_edit_drafts_owner",
        ),
    )
    op.create_index(
        "ix_knowledge_edit_drafts_library", "knowledge_edit_drafts", ["workspace_id", "kb_id", "updated_at"],
    )
    op.create_index(
        "uq_knowledge_edit_drafts_active_root", "knowledge_edit_drafts", ["kb_id", "root_document_id"], unique=True,
        postgresql_where=sa.text("root_document_id IS NOT NULL AND status <> 'frozen'"),
    )
    op.create_table(
        "knowledge_edit_checkpoints",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("draft_id", sa.Uuid(), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("object_key", sa.String(512), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("saved_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["draft_id"], ["knowledge_edit_drafts.id"], name="fk_knowledge_edit_checkpoints_draft", ondelete="CASCADE",
        ),
        sa.UniqueConstraint("draft_id", "epoch", "sha256", "kind", name="uq_knowledge_edit_checkpoints_content"),
    )
    op.execute("UPDATE system_metadata SET value = '43' WHERE key = 'schema_version'")


def downgrade() -> None:
    """只有未产生工作稿时才能移除编辑数据结构。"""
    op.execute(
        """DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM knowledge_edit_drafts) THEN
            RAISE EXCEPTION 'Knowledge editing drafts must remain recoverable';
        END IF;
        END $$"""
    )
    op.drop_table("knowledge_edit_checkpoints")
    op.drop_table("knowledge_edit_drafts")
    op.execute("UPDATE system_metadata SET value = '42' WHERE key = 'schema_version'")
