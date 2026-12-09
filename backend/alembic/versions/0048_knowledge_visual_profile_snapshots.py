"""索引运行固定视觉解析服务修订。"""

import sqlalchemy as sa

from alembic import op

revision: str = "0048_knowledge_visual_profile_snapshots"
down_revision: str = "0047_control_library_operations"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """保留每次索引运行实际使用的视觉服务身份与地址。"""
    # 该分支开始使用超过 Alembic 默认 32 字符上限的修订号，先扩列才能由 Alembic 写入新 head。
    op.alter_column(
        "alembic_version",
        "version_num",
        existing_type=sa.String(length=32),
        type_=sa.String(length=128),
        existing_nullable=False,
    )
    op.add_column("knowledge_index_runs", sa.Column("visual_service_url", sa.String(500), nullable=True))
    op.add_column("knowledge_index_runs", sa.Column("visual_model", sa.String(100), nullable=True))
    op.add_column("knowledge_index_runs", sa.Column("visual_revision", sa.String(100), nullable=True))
    op.execute("UPDATE system_metadata SET value = '48' WHERE key = 'schema_version'")


def downgrade() -> None:
    """移除视觉服务快照字段。"""
    op.drop_column("knowledge_index_runs", "visual_revision")
    op.drop_column("knowledge_index_runs", "visual_model")
    op.drop_column("knowledge_index_runs", "visual_service_url")
