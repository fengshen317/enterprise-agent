"""保留知识库迁移期间可对账的连续业务变更。"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "0037_knowledge_changes"
down_revision: str = "0036_knowledge_preview"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """记录每库独立的水位及文档删除后仍可查询的事件。"""
    op.add_column(
        "knowledge_bases", sa.Column("migration_sequence", sa.BigInteger(), nullable=False, server_default="0"),
    )
    op.add_column("knowledge_bases", sa.Column("migration_verified_sequence", sa.BigInteger()))
    op.add_column("knowledge_bases", sa.Column("migration_release_sequence", sa.BigInteger()))
    op.create_table(
        "knowledge_migration_changes",
        sa.Column("kb_id", sa.Uuid(), sa.ForeignKey("knowledge_bases.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("sequence", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("document_id", sa.Uuid()),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.execute("UPDATE system_metadata SET value = '37' WHERE key = 'schema_version'")


def downgrade() -> None:
    """仅移除迁移日志及水位，保留知识库原件与索引。"""
    op.drop_table("knowledge_migration_changes")
    for column in ("migration_release_sequence", "migration_verified_sequence", "migration_sequence"):
        op.drop_column("knowledge_bases", column)
    op.execute("UPDATE system_metadata SET value = '36' WHERE key = 'schema_version'")
