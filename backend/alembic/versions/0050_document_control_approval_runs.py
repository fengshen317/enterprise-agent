"""为多节点文控审批保存模板快照、每轮实例和逐人待办。"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0050_document_control_approval_runs"
down_revision: str = "0049_knowledge_library_visual_setting"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """新增多节点工作流数据结构，旧单人审批记录继续留在原表。"""
    op.alter_column(
        "document_control_revisions",
        "reviewer_id",
        existing_type=postgresql.UUID(as_uuid=True),
        nullable=True,
    )
    op.add_column(
        "knowledge_bases",
        sa.Column(
            "document_control_config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
    )
    op.create_table(
        "document_control_approval_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("round_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("template_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("current_node_index", sa.Integer(), server_default="0", nullable=False),
        sa.Column("state_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("expected_current_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("candidate_sha256", sa.String(length=64), nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('review', 'returned', 'approved', 'released', 'withdrawn', 'needs_reassignment')",
            name=op.f("ck_document_control_approval_runs_status"),
        ),
        sa.ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["knowledge_documents.id", "knowledge_documents.workspace_id"],
            name="fk_document_control_approval_run_document",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("document_id", "round_number", name="uq_document_control_approval_run_round"),
        sa.UniqueConstraint("id", "workspace_id", name="uq_document_control_approval_run_workspace"),
    )
    op.create_index(
        "ix_document_control_approval_runs_document",
        "document_control_approval_runs",
        ["document_id", "round_number"],
    )
    op.create_table(
        "document_control_approval_tasks",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("node_index", sa.Integer(), nullable=False),
        sa.Column("node_name", sa.String(length=100), nullable=False),
        sa.Column("decision_mode", sa.String(length=8), nullable=False),
        sa.Column("assignee_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("comment", sa.Text(), server_default="", nullable=False),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "decision_mode IN ('all', 'any')",
            name=op.f("ck_document_control_approval_tasks_decision_mode"),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'returned', 'closed')",
            name=op.f("ck_document_control_approval_tasks_status"),
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "workspace_id"],
            ["document_control_approval_runs.id", "document_control_approval_runs.workspace_id"],
            name="fk_document_control_approval_task_run",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "assignee_id"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_approval_task_member",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "node_index", "assignee_id", name="uq_document_control_approval_task_assignee"),
    )
    op.create_index(
        "ix_document_control_approval_tasks_inbox",
        "document_control_approval_tasks",
        ["workspace_id", "assignee_id", "status"],
    )
    op.execute("UPDATE system_metadata SET value = '50' WHERE key = 'schema_version'")


def downgrade() -> None:
    """删除新增审批数据结构，不转换或覆盖原有单人审批记录。"""
    op.drop_index("ix_document_control_approval_tasks_inbox", table_name="document_control_approval_tasks")
    op.drop_table("document_control_approval_tasks")
    op.drop_index("ix_document_control_approval_runs_document", table_name="document_control_approval_runs")
    op.drop_table("document_control_approval_runs")
    op.drop_column("knowledge_bases", "document_control_config")
    op.alter_column(
        "document_control_revisions",
        "reviewer_id",
        existing_type=postgresql.UUID(as_uuid=True),
        nullable=False,
    )
