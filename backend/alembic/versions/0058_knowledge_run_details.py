"""索引批次内固定分块策略、耗时和提取式摘要。"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0058_knowledge_run_details"
down_revision = "0057_knowledge_answer_and_reranker_models"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """旧批次没有诊断数据，保留其原始索引。"""
    op.add_column("knowledge_index_runs", sa.Column("details", JSONB(), nullable=True))
    op.execute("UPDATE system_metadata SET value = '58' WHERE key = 'schema_version'")


def downgrade() -> None:
    """移除诊断信息，保留各批次正文。"""
    op.drop_column("knowledge_index_runs", "details")
    op.execute("UPDATE system_metadata SET value = '57' WHERE key = 'schema_version'")
