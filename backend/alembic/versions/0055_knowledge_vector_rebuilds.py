"""增加知识库向量候选重建任务。"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0055_knowledge_vector_rebuilds"
down_revision: str = "0054_document_control_reminders"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """保存模型身份与每库重建进度，旧活动指针继续服务查询。"""
    op.add_column(
        "knowledge_bases", sa.Column("vector_rebuild_status", sa.String(16), server_default="idle", nullable=False)
    )
    op.add_column("knowledge_index_runs", sa.Column("embedding_model", sa.String(200), nullable=True))
    op.add_column("knowledge_index_runs", sa.Column("embedding_revision", sa.String(100), nullable=True))
    op.create_table(
        "knowledge_vector_rebuild_jobs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("kb_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("requested_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_model", sa.String(200), nullable=False),
        sa.Column("source_revision", sa.String(100), nullable=False),
        sa.Column("target_model", sa.String(200), nullable=False),
        sa.Column("target_revision", sa.String(100), nullable=False),
        sa.Column("target_dimensions", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), server_default="queued", nullable=False),
        sa.Column("total_items", sa.Integer(), server_default="0", nullable=False),
        sa.Column("completed_items", sa.Integer(), server_default="0", nullable=False),
        sa.Column("failed_items", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued','building','validating','completed','failed')",
            name="ck_knowledge_vector_rebuild_jobs_status",
        ),
        sa.ForeignKeyConstraint(
            ["kb_id", "workspace_id"], ["knowledge_bases.id", "knowledge_bases.workspace_id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "requested_by"], ["workspace_memberships.workspace_id", "workspace_memberships.user_id"]
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "kb_id", "workspace_id", name="uq_knowledge_vector_rebuild_jobs_scope"),
    )
    op.create_index(
        "ix_knowledge_vector_rebuild_jobs_library",
        "knowledge_vector_rebuild_jobs",
        ["workspace_id", "kb_id", "created_at", "id"],
    )
    op.create_table(
        "knowledge_vector_rebuild_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("kb_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_sha256", sa.String(64), nullable=False),
        sa.Column("expected_chunk_count", sa.Integer(), nullable=False),
        sa.Column("target_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.String(16), server_default="queued", nullable=False),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued','building','completed','failed')", name="ck_knowledge_vector_rebuild_items_status"
        ),
        sa.ForeignKeyConstraint(
            ["job_id", "kb_id", "workspace_id"],
            [
                "knowledge_vector_rebuild_jobs.id",
                "knowledge_vector_rebuild_jobs.kb_id",
                "knowledge_vector_rebuild_jobs.workspace_id",
            ],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["knowledge_documents.id", "knowledge_documents.workspace_id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["source_run_id"], ["knowledge_index_runs.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["target_run_id"], ["knowledge_index_runs.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("job_id", "document_id", name="uq_knowledge_vector_rebuild_items_document"),
    )
    op.create_index(
        "ix_knowledge_vector_rebuild_items_queue", "knowledge_vector_rebuild_items", ["status", "created_at", "id"]
    )
    op.execute(
        "UPDATE knowledge_index_runs r SET embedding_model = k.embedding_model, "
        "embedding_revision = k.embedding_revision FROM knowledge_bases k WHERE r.kb_id = k.id"
    )
    op.execute("UPDATE system_metadata SET value = '55' WHERE key = 'schema_version'")


def downgrade() -> None:
    """移除候选重建队列与模型快照。"""
    op.drop_index("ix_knowledge_vector_rebuild_items_queue", table_name="knowledge_vector_rebuild_items")
    op.drop_table("knowledge_vector_rebuild_items")
    op.drop_index("ix_knowledge_vector_rebuild_jobs_library", table_name="knowledge_vector_rebuild_jobs")
    op.drop_table("knowledge_vector_rebuild_jobs")
    op.drop_column("knowledge_index_runs", "embedding_revision")
    op.drop_column("knowledge_index_runs", "embedding_model")
    op.drop_column("knowledge_bases", "vector_rebuild_status")
