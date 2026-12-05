"""保存已对账的独立 RAGFlow 回放路由。"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "0038_knowledge_replay"
down_revision: str = "0037_knowledge_changes"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """新增单库回放路由，已有库继续使用原路由。"""
    op.add_column("knowledge_bases", sa.Column("replay_target", JSONB()))
    op.execute("UPDATE system_metadata SET value = '38' WHERE key = 'schema_version'")


def downgrade() -> None:
    """降级前恢复原生检索，避免旧应用误用回放状态。"""
    op.execute("UPDATE knowledge_bases SET migration_phase = 'released' WHERE migration_phase = 'replay_legacy'")
    op.drop_column("knowledge_bases", "replay_target")
    op.execute("UPDATE system_metadata SET value = '37' WHERE key = 'schema_version'")
