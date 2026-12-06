"""支持按库开放在线编辑并保留已在编辑器中使用的库。"""

import sqlalchemy as sa

from alembic import op

revision: str = "0044_knowledge_editor_rollout"
down_revision: str = "0043_knowledge_editing"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """默认暂停在线编辑，已有工作稿的试点库继续可用。"""
    op.add_column(
        "knowledge_bases", sa.Column("online_editing_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.execute("""
        UPDATE knowledge_bases AS kb SET online_editing_enabled = TRUE
        WHERE kb.id IN (SELECT kb_id FROM knowledge_edit_drafts)
    """)
    op.execute("UPDATE system_metadata SET value = '44' WHERE key = 'schema_version'")


def downgrade() -> None:
    """恢复旧版的统一开放行为，并保留工作稿和已发布版本。"""
    op.drop_column("knowledge_bases", "online_editing_enabled")
    op.execute("UPDATE system_metadata SET value = '43' WHERE key = 'schema_version'")
