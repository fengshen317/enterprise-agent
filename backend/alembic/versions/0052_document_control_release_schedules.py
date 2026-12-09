"""持久化预约发行快照供后台到期执行。"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0052_document_control_release_schedules"
down_revision: str = "0051_document_control_reassignments"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """保存计划时间、收件名单、原件摘要及生效基线。"""
    op.create_table(
        "document_control_release_schedules",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("requested_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="queued", nullable=False),
        sa.Column("recipient_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("expected_current_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("candidate_sha256", sa.String(length=64), nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'processing', 'released', 'failed', 'cancelled')",
            name="ck_document_control_release_schedules_status",
        ),
        sa.ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["knowledge_documents.id", "knowledge_documents.workspace_id"],
            name="fk_document_control_schedule_document",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "requested_by"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_schedule_requester",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_document_control_schedule_due",
        "document_control_release_schedules",
        ["status", "scheduled_at"],
    )
    op.execute("UPDATE system_metadata SET value = '52' WHERE key = 'schema_version'")


def downgrade() -> None:
    """移除预约发行队列。"""
    op.drop_index("ix_document_control_schedule_due", table_name="document_control_release_schedules")
    op.drop_table("document_control_release_schedules")
