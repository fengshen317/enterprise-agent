"""增加审批催办收件箱，并扩展文控事件。"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0054_document_control_reminders"
down_revision: str = "0053_document_control_receipt_batches"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """保存送达人、接收人和已读状态，避免仅依赖临时推送。"""
    op.create_table(
        "document_control_reminders",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("task_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("sender_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("recipient_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["task_id"], ["document_control_approval_tasks.id"],
            name="fk_document_control_reminder_task", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "sender_id"], ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_reminder_sender",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "recipient_id"], ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_reminder_recipient",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_document_control_reminders_inbox",
        "document_control_reminders",
        ["workspace_id", "recipient_id", "read_at"],
    )
    op.create_index(
        "ix_document_control_reminders_task",
        "document_control_reminders",
        ["task_id", "created_at"],
    )
    op.drop_constraint(op.f("ck_document_control_events_event_type"), "document_control_events", type_="check")
    op.create_check_constraint(
        op.f("ck_document_control_events_event_type"),
        "document_control_events",
        "event_type IN ('submitted', 'approved', 'returned', 'released', 'replaced', "
        "'acknowledged', 'reassigned', 'resent', 'waived', 'reminded')",
    )
    op.execute("UPDATE system_metadata SET value = '54' WHERE key = 'schema_version'")


def downgrade() -> None:
    """撤销新提醒；已有 reminded 事件时先整理事件再回退约束。"""
    op.drop_constraint(op.f("ck_document_control_events_event_type"), "document_control_events", type_="check")
    op.create_check_constraint(
        op.f("ck_document_control_events_event_type"),
        "document_control_events",
        "event_type IN ('submitted', 'approved', 'returned', 'released', 'replaced', "
        "'acknowledged', 'reassigned', 'resent', 'waived')",
    )
    op.drop_index("ix_document_control_reminders_task", table_name="document_control_reminders")
    op.drop_index("ix_document_control_reminders_inbox", table_name="document_control_reminders")
    op.drop_table("document_control_reminders")
