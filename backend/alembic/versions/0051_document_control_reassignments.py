"""为审批人改派保留原因、原成员、新成员及操作人。"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0051_document_control_reassignments"
down_revision: str = "0050_document_control_approval_runs"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """新增可审计改派记录，不覆盖待办当前数据以外的历史审批意见。"""
    op.create_table(
        "document_control_approval_reassignments",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("task_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("actor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("previous_assignee_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("new_assignee_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id", "workspace_id"],
            ["document_control_approval_runs.id", "document_control_approval_runs.workspace_id"],
            name="fk_document_control_reassignment_run",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "actor_id"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_reassignment_actor",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "previous_assignee_id"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_reassignment_previous_member",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "new_assignee_id"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_reassignment_new_member",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.drop_constraint(op.f("ck_document_control_events_event_type"), "document_control_events", type_="check")
    op.create_check_constraint(
        op.f("ck_document_control_events_event_type"),
        "document_control_events",
        "event_type IN ('submitted', 'approved', 'returned', 'released', 'replaced', 'acknowledged', 'reassigned')",
    )
    op.execute("UPDATE system_metadata SET value = '51' WHERE key = 'schema_version'")


def downgrade() -> None:
    """删除改派审计记录表。"""
    op.drop_table("document_control_approval_reassignments")
    op.drop_constraint(op.f("ck_document_control_events_event_type"), "document_control_events", type_="check")
    op.create_check_constraint(
        op.f("ck_document_control_events_event_type"),
        "document_control_events",
        "event_type IN ('submitted', 'approved', 'returned', 'released', 'replaced', 'acknowledged')",
    )
