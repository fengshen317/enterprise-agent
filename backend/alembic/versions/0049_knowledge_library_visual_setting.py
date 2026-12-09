"""保存知识库级视觉解析开关。"""

import sqlalchemy as sa

from alembic import op

revision: str = "0049_knowledge_library_visual_setting"
down_revision: str = "0048_knowledge_visual_profile_snapshots"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """默认沿用现有视觉解析行为，由库管理员逐库关闭。"""
    op.add_column(
        "knowledge_bases",
        sa.Column("native_visual_enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.execute("UPDATE system_metadata SET value = '49' WHERE key = 'schema_version'")


def downgrade() -> None:
    """移除库级视觉解析开关。"""
    op.drop_column("knowledge_bases", "native_visual_enabled")
