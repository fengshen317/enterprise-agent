"""保存知识库原件路径和可恢复的向量构建状态。"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0034_native_knowledge"
down_revision: str = "0033"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """旧知识库保留既有引擎与文档标识。"""
    op.add_column("knowledge_bases", sa.Column("backend", sa.String(16), nullable=False, server_default="ragflow"))
    op.add_column("knowledge_bases", sa.Column("embedding_revision", sa.String(100), nullable=False, server_default=""))
    op.add_column("knowledge_documents", sa.Column("object_key", sa.String(512), nullable=True))
    op.create_unique_constraint("uq_knowledge_documents_object_key", "knowledge_documents", ["object_key"])
    op.add_column("knowledge_documents", sa.Column("active_run_id", sa.Uuid(), nullable=True))
    op.add_column("knowledge_documents", sa.Column("pending_run_id", sa.Uuid(), nullable=True))
    op.add_column("knowledge_documents", sa.Column("index_lease_until", sa.DateTime(timezone=True), nullable=True))
    op.add_column("knowledge_documents", sa.Column("index_attempt", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("knowledge_documents", sa.Column("version_root_id", sa.Uuid(), nullable=True))
    op.add_column("knowledge_documents", sa.Column("version_number", sa.Integer(), nullable=False, server_default="1"))
    op.add_column(
        "knowledge_documents", sa.Column("is_current", sa.Boolean(), nullable=False, server_default=sa.true())
    )
    op.add_column("knowledge_documents", sa.Column("published_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("knowledge_documents", sa.Column("change_summary", sa.Text(), nullable=False, server_default=""))
    op.add_column("knowledge_documents", sa.Column("upload_idempotency_key", sa.String(100), nullable=True))
    op.create_foreign_key(
        "fk_knowledge_documents_version_root", "knowledge_documents", "knowledge_documents",
        ["version_root_id", "workspace_id"], ["id", "workspace_id"],
    )
    op.create_unique_constraint(
        "uq_knowledge_documents_version", "knowledge_documents", ["version_root_id", "version_number"]
    )
    op.create_index(
        "uq_knowledge_documents_current_version", "knowledge_documents",
        [sa.text("coalesce(version_root_id, id)")], unique=True, postgresql_where=sa.text("is_current"),
    )
    op.create_table(
        "knowledge_indexed_chunks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("positions", postgresql.JSONB(), nullable=False),
        sa.Column("identifier_terms", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.ForeignKeyConstraint(
            ["document_id", "workspace_id"], ["knowledge_documents.id", "knowledge_documents.workspace_id"],
            name="fk_knowledge_indexed_chunks_document", ondelete="CASCADE",
        ),
        sa.UniqueConstraint("document_id", "run_id", "ordinal", name="uq_knowledge_indexed_chunks_ordinal"),
    )
    op.create_index(
        "ix_knowledge_indexed_chunks_identifiers", "knowledge_indexed_chunks", ["identifier_terms"],
        postgresql_using="gin",
    )
    op.execute("UPDATE system_metadata SET value = '34' WHERE key = 'schema_version'")


def downgrade() -> None:
    """测试环境撤回原生索引结构。"""
    op.drop_table("knowledge_indexed_chunks")
    op.drop_index("uq_knowledge_documents_current_version", table_name="knowledge_documents")
    op.drop_constraint("uq_knowledge_documents_version", "knowledge_documents", type_="unique")
    op.drop_constraint("fk_knowledge_documents_version_root", "knowledge_documents", type_="foreignkey")
    op.drop_constraint("uq_knowledge_documents_object_key", "knowledge_documents", type_="unique")
    for column in ("upload_idempotency_key", "change_summary", "published_at", "is_current",
                   "version_number", "version_root_id"):
        op.drop_column("knowledge_documents", column)
    for column in ("index_attempt", "index_lease_until", "pending_run_id", "active_run_id", "object_key"):
        op.drop_column("knowledge_documents", column)
    op.drop_column("knowledge_bases", "embedding_revision")
    op.drop_column("knowledge_bases", "backend")
    op.execute("UPDATE system_metadata SET value = '33' WHERE key = 'schema_version'")
