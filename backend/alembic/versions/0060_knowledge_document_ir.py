"""保存原生解析批次的独立中间文档。"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0060_knowledge_document_ir"
down_revision = "0059_document_operations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """历史解析批次无需回填，重新解析后才产生中间文档。"""
    op.add_column("knowledge_index_runs", sa.Column("document_ir", JSONB, nullable=True))


def downgrade() -> None:
    """回退时保留所有既有原件和索引。"""
    op.drop_column("knowledge_index_runs", "document_ir")
