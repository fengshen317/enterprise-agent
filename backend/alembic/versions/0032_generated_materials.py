"""区分员工上传附件和序列生成的个人材料，保留全部原件。"""

import sqlalchemy as sa

from alembic import op

revision: str = "0032"
down_revision: str = "0031"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """仅将本人助手消息中有生成记录的历史文件识别为个人材料。"""
    op.add_column("chat_attachments", sa.Column("origin", sa.String(16), nullable=False, server_default="uploaded"))
    # 不凭文件名、格式或内容猜测来源，历史上传和无法核实来源的文件都保留为附件。
    op.execute("""
        UPDATE chat_attachments AS attachment SET origin = 'generated'
        WHERE EXISTS (
            SELECT 1 FROM messages AS message
            JOIN conversations AS conversation ON conversation.id = message.conversation_id
            WHERE message.role = 'assistant'
              AND conversation.workspace_id = attachment.workspace_id
              AND conversation.created_by_user_id = attachment.owner_user_id
              AND message.attachments @> jsonb_build_array(jsonb_build_object('id', attachment.id::text))
        )
    """)
    op.create_check_constraint("origin", "chat_attachments", "origin IN ('uploaded', 'generated')")
    op.execute("UPDATE system_metadata SET value = '32' WHERE key = 'schema_version'")


def downgrade() -> None:
    """只撤销来源分类，原件、文本和历史消息引用均保留。"""
    op.drop_constraint("origin", "chat_attachments", type_="check")
    op.drop_column("chat_attachments", "origin")
    op.execute("UPDATE system_metadata SET value = '31' WHERE key = 'schema_version'")
