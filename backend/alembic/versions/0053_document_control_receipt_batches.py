"""支持签收补发批次和有原因免签。"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0053_document_control_receipt_batches"
down_revision: str = "0052_document_control_release_schedules"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """旧发行视为第 1 批，追加发行不覆盖先前的收件名单。"""
    op.drop_constraint("uq_document_control_issues_document", "document_control_issues", type_="unique")
    op.add_column(
        "document_control_issues",
        sa.Column("batch_number", sa.Integer(), server_default="1", nullable=False),
    )
    op.add_column("document_control_issues", sa.Column("batch_reason", sa.Text(), nullable=True))
    op.add_column("document_control_receipts", sa.Column("waived_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("document_control_receipts", sa.Column("waived_by", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("document_control_receipts", sa.Column("waiver_reason", sa.Text(), nullable=True))
    op.create_foreign_key(
        "fk_document_control_receipts_waiver_actor",
        "document_control_receipts",
        "workspace_memberships",
        ["workspace_id", "waived_by"],
        ["workspace_id", "user_id"],
    )
    op.drop_constraint(op.f("ck_document_control_events_event_type"), "document_control_events", type_="check")
    op.create_check_constraint(
        op.f("ck_document_control_events_event_type"),
        "document_control_events",
        "event_type IN ('submitted', 'approved', 'returned', 'released', 'replaced', "
        "'acknowledged', 'reassigned', 'resent', 'waived')",
    )
    op.execute("UPDATE system_metadata SET value = '53' WHERE key = 'schema_version'")


def downgrade() -> None:
    """回退新签收字段；若已有补发批次，恢复唯一约束将失败并要求先清理新数据。"""
    op.drop_constraint(op.f("ck_document_control_events_event_type"), "document_control_events", type_="check")
    op.create_check_constraint(
        op.f("ck_document_control_events_event_type"),
        "document_control_events",
        "event_type IN ('submitted', 'approved', 'returned', 'released', 'replaced', 'acknowledged', 'reassigned')",
    )
    op.drop_constraint("fk_document_control_receipts_waiver_actor", "document_control_receipts", type_="foreignkey")
    op.drop_column("document_control_receipts", "waiver_reason")
    op.drop_column("document_control_receipts", "waived_by")
    op.drop_column("document_control_receipts", "waived_at")
    op.drop_column("document_control_issues", "batch_reason")
    op.drop_column("document_control_issues", "batch_number")
    op.create_unique_constraint(
        "uq_document_control_issues_document",
        "document_control_issues",
        ["document_id"],
    )
