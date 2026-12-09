"""允许知识库固定选择视觉解析档案。"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0056_knowledge_library_visual_profiles"
down_revision: str = "0055_knowledge_vector_rebuilds"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """保存库级视觉档案标识，使后续解析不随系统默认切换漂移。"""
    op.add_column("knowledge_bases", sa.Column("native_visual_profile_id", sa.String(32), nullable=True))
    op.add_column("knowledge_documents", sa.Column("native_config_snapshot", postgresql.JSONB(), nullable=True))
    op.execute("UPDATE system_metadata SET value = '56' WHERE key = 'schema_version'")


def downgrade() -> None:
    """恢复由系统默认视觉档案驱动的兼容行为。"""
    op.drop_column("knowledge_documents", "native_config_snapshot")
    op.drop_column("knowledge_bases", "native_visual_profile_id")
