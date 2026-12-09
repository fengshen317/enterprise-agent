"""增加知识库级问答与重排模型绑定。"""

import sqlalchemy as sa

from alembic import op

revision: str = "0057_knowledge_answer_and_reranker_models"
down_revision: str = "0056_knowledge_library_visual_profiles"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """让知识库可独立选择问答和候选重排模型。"""
    op.add_column("knowledge_bases", sa.Column("answer_model_profile_id", sa.Uuid(), nullable=True))
    op.add_column("knowledge_bases", sa.Column("reranker_model_profile_id", sa.Uuid(), nullable=True))
    op.execute("UPDATE system_metadata SET value = '57' WHERE key = 'schema_version'")


def downgrade() -> None:
    """退回到仅使用部署默认问答与向量相似度排序。"""
    op.drop_column("knowledge_bases", "reranker_model_profile_id")
    op.drop_column("knowledge_bases", "answer_model_profile_id")
