"""保存 Office 预览产物和独立领取状态。"""

import sqlalchemy as sa

from alembic import op

revision: str = "0036_knowledge_preview"
down_revision: str = "0035_knowledge_shadow"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """向后兼容原有文档和索引运行。"""
    op.add_column("knowledge_documents", sa.Column("preview_key", sa.String(512)))
    op.add_column("knowledge_documents", sa.Column("preview_status", sa.String(16)))
    op.add_column("knowledge_documents", sa.Column("preview_run_id", sa.Uuid()))
    op.add_column("knowledge_documents", sa.Column("preview_lease_until", sa.DateTime(timezone=True)))
    op.execute("UPDATE system_metadata SET value = '36' WHERE key = 'schema_version'")


def downgrade() -> None:
    """移除预览调度信息，已有原件下载继续可用。"""
    for column in ("preview_key", "preview_status", "preview_run_id", "preview_lease_until"):
        op.drop_column("knowledge_documents", column)
    op.execute("UPDATE system_metadata SET value = '35' WHERE key = 'schema_version'")
