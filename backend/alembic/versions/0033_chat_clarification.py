"""记录问答中的待答卡片、用户选择和接续上下文。"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0033"
down_revision: str = "0032"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """允许既有运行和历史消息保留空值。"""
    op.add_column("messages", sa.Column("clarification", postgresql.JSONB(), nullable=True))
    op.add_column("runs", sa.Column("clarification_context", postgresql.JSONB(), nullable=True))
    op.add_column("tool_calls", sa.Column("source_chunks", postgresql.JSONB(), nullable=True))
    op.execute("UPDATE system_metadata SET value = '33' WHERE key = 'schema_version'")


def downgrade() -> None:
    """移除卡片元数据，保留问答正文。"""
    op.drop_column("tool_calls", "source_chunks")
    op.drop_column("runs", "clarification_context")
    op.drop_column("messages", "clarification")
    op.execute("UPDATE system_metadata SET value = '32' WHERE key = 'schema_version'")
