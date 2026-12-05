"""单库逐份暂存原生索引供影子评测。"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0037_knowledge_shadow"
down_revision: str = "0036_native_knowledge"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """添加暂存状态，已有读路径继续使用当前引擎。"""
    op.add_column("knowledge_bases", sa.Column("migration_phase", sa.String(16)))
    op.add_column("knowledge_bases", sa.Column("staged_embedding_model", sa.String(200)))
    op.add_column("knowledge_bases", sa.Column("staged_embedding_revision", sa.String(100)))
    op.add_column("knowledge_bases", sa.Column("legacy_embedding_model", sa.String(200)))
    op.add_column("knowledge_bases", sa.Column("legacy_embedding_revision", sa.String(100)))
    op.add_column("knowledge_documents", sa.Column("staged_run_id", sa.Uuid()))
    op.add_column("knowledge_documents", sa.Column("staged_sha256", sa.String(64)))
    op.add_column("knowledge_documents", sa.Column("staged_chunk_count", sa.Integer()))
    op.add_column("knowledge_documents", sa.Column("legacy_index_state", postgresql.JSONB()))
    op.execute("UPDATE system_metadata SET value = '37' WHERE key = 'schema_version'")


def downgrade() -> None:
    """移除影子路由信息，保留文档和可重建索引。"""
    for column in ("staged_run_id", "staged_sha256", "staged_chunk_count", "legacy_index_state"):
        op.drop_column("knowledge_documents", column)
    for column in (
        "migration_phase", "staged_embedding_model", "staged_embedding_revision",
        "legacy_embedding_model", "legacy_embedding_revision",
    ):
        op.drop_column("knowledge_bases", column)
    op.execute("UPDATE system_metadata SET value = '36' WHERE key = 'schema_version'")
