"""增加个人对话项目及会话归类。"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0061_conversation_projects"
down_revision: str = "0060_knowledge_document_ir"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """保存项目和置顶，已有会话自动视为未归类。"""
    op.create_table(
        "conversation_projects",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.String(1000), nullable=False, server_default=""),
    )
    op.create_index("ix_conversation_projects_owner", "conversation_projects", ["workspace_id", "user_id"])
    op.create_table(
        "conversation_organization",
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("conversations.id"), primary_key=True),
        sa.Column("project_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("conversation_projects.id")),
        sa.Column("pinned", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index("ix_conversation_organization_project", "conversation_organization", ["project_id"])
    op.execute("UPDATE system_metadata SET value = '61' WHERE key = 'schema_version'")


def downgrade() -> None:
    """撤回项目元数据，保留会话与消息。"""
    op.drop_table("conversation_organization")
    op.drop_table("conversation_projects")
    op.execute("UPDATE system_metadata SET value = '59' WHERE key = 'schema_version'")
