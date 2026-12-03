"""保存浏览器配对、只读结果、会话和站点授权。"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "0034"
down_revision: str = "0033"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """创建按成员范围隔离且带有效期的浏览器记录。"""
    op.create_table(
        "browser_records",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("lookup", sa.String(64), unique=True),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_browser_records_owner_kind", "browser_records", ["workspace_id", "user_id", "kind", "created_at"]
    )
    op.create_index("ix_browser_records_expires_at", "browser_records", ["expires_at"])
    op.execute("UPDATE system_metadata SET value = '34' WHERE key = 'schema_version'")


def downgrade() -> None:
    """删除浏览器试点的独立记录。"""
    op.drop_table("browser_records")
    op.execute("UPDATE system_metadata SET value = '33' WHERE key = 'schema_version'")
