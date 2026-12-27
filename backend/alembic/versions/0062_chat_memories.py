"""按工作空间和本人隔离的问答偏好与项目记忆。"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0062_chat_memories"
down_revision: str = "0061_conversation_projects"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """新表不从历史对话回填，只有用户确认的内容才可成为长期记忆。"""
    op.create_table(
        "chat_memory_settings",
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.ForeignKeyConstraint(
            ["workspace_id", "user_id"], ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            ondelete="CASCADE",
        ),
    )
    op.create_table(
        "chat_memories",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("project_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("conversation_projects.id", ondelete="CASCADE")),
        sa.Column("content", sa.String(300), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(
            ["workspace_id", "user_id"], ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("length(trim(content)) > 0 AND version > 0", name="valid_content"),
    )
    op.create_index("ix_chat_memories_owner", "chat_memories", ["workspace_id", "user_id", "project_id"])
    op.execute("UPDATE system_metadata SET value = '62' WHERE key = 'schema_version'")


def downgrade() -> None:
    """只撤销记忆及开关，保留原有对话。"""
    op.drop_table("chat_memories")
    op.drop_table("chat_memory_settings")
    op.execute("UPDATE system_metadata SET value = '61' WHERE key = 'schema_version'")
