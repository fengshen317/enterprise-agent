"""为文档提交、发布及重新解析保存事务回执。"""

import sqlalchemy as sa

from alembic import op

revision = "0059_document_operations"
down_revision = "0058_knowledge_run_details"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """仅新增回执表，既有文件和历史流程无需回填。"""
    op.create_table(
        "knowledge_document_operations",
        sa.Column("document_id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), primary_key=True),
        sa.Column("actor_id", sa.Uuid(), primary_key=True),
        sa.Column("operation_id", sa.Uuid(), primary_key=True),
        sa.Column("write_request_id", sa.String(32), nullable=True),
        sa.Column("operation", sa.String(12), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["knowledge_documents.id", "knowledge_documents.workspace_id"],
            ondelete="CASCADE",
            name="fk_knowledge_document_operations_document",
        ),
        sa.CheckConstraint("operation IN ('submit', 'release', 'parse')", name="operation"),
    )
    op.execute("UPDATE system_metadata SET value = '59' WHERE key = 'schema_version'")


def downgrade() -> None:
    """回退仅移除操作回执，保留已成功提交的业务数据。"""
    op.drop_table("knowledge_document_operations")
    op.execute("UPDATE system_metadata SET value = '58' WHERE key = 'schema_version'")
