"""原生库分块设置与索引运行时间线。"""

import sqlalchemy as sa

from alembic import op

revision: str = "0047_control_library_operations"
down_revision: str = "0046_knowledge_folders"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """为旧库补默认分块参数，之后每次运行记录自己的配置快照。"""
    op.add_column("knowledge_bases", sa.Column(
        "native_chunk_characters", sa.Integer(), server_default="512", nullable=False,
    ))
    op.add_column("knowledge_bases", sa.Column(
        "native_overlap_characters", sa.Integer(), server_default="64", nullable=False,
    ))
    op.create_check_constraint(op.f("ck_knowledge_bases_native_chunk_characters"), "knowledge_bases",
                               "native_chunk_characters BETWEEN 256 AND 2048")
    op.create_check_constraint(op.f("ck_knowledge_bases_native_overlap_characters"), "knowledge_bases",
                               "native_overlap_characters BETWEEN 0 AND 128")
    op.create_table(
        "knowledge_index_runs",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("workspace_id", sa.UUID(), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kb_id", sa.UUID(), sa.ForeignKey("knowledge_bases.id", ondelete="CASCADE"), nullable=False),
        sa.Column("document_id", sa.UUID(), sa.ForeignKey("knowledge_documents.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("max_chunk_characters", sa.Integer(), nullable=False),
        sa.Column("overlap_characters", sa.Integer(), nullable=False),
        sa.Column("chunk_count", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('running', 'succeeded', 'failed', 'superseded')", name="status"),
    )
    op.create_index("ix_knowledge_index_runs_library", "knowledge_index_runs",
                    ["workspace_id", "kb_id", "started_at", "id"])
    op.create_index("ix_knowledge_permission_audits_target", "knowledge_permission_audits",
                    ["workspace_id", "target_id", "created_at", "id"])
    op.execute("UPDATE system_metadata SET value = '47' WHERE key = 'schema_version'")


def downgrade() -> None:
    """回退运行记录结构，不修改文档原件和有效索引。"""
    op.drop_index("ix_knowledge_index_runs_library", table_name="knowledge_index_runs")
    op.drop_table("knowledge_index_runs")
    op.drop_index("ix_knowledge_permission_audits_target", table_name="knowledge_permission_audits")
    op.drop_constraint(op.f("ck_knowledge_bases_native_overlap_characters"), "knowledge_bases", type_="check")
    op.drop_constraint(op.f("ck_knowledge_bases_native_chunk_characters"), "knowledge_bases", type_="check")
    op.drop_column("knowledge_bases", "native_overlap_characters")
    op.drop_column("knowledge_bases", "native_chunk_characters")
    op.execute("UPDATE system_metadata SET value = '46' WHERE key = 'schema_version'")
