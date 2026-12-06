"""持久化候选原件的审批指纹。"""

import sqlalchemy as sa

from alembic import op

revision: str = "0045_document_review_digest"
down_revision: str = "0044_knowledge_editor_rollout"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """用已绑定物理版本的指纹接续旧审批，保留原有历史事件。"""
    op.add_column("document_control_revisions", sa.Column("candidate_sha256", sa.String(64), nullable=True))
    op.add_column("document_control_events", sa.Column("candidate_sha256", sa.String(64), nullable=True))
    op.execute("""
        UPDATE document_control_revisions AS review SET candidate_sha256 = doc.sha256
        FROM knowledge_documents AS doc
        WHERE review.document_id = doc.id AND review.workspace_id = doc.workspace_id
    """)
    op.alter_column("document_control_revisions", "candidate_sha256", existing_type=sa.String(64), nullable=False)
    op.execute("UPDATE system_metadata SET value = '45' WHERE key = 'schema_version'")


def downgrade() -> None:
    """恢复原审批结构，保留原件、审批意见和收文记录。"""
    op.drop_column("document_control_events", "candidate_sha256")
    op.drop_column("document_control_revisions", "candidate_sha256")
    op.execute("UPDATE system_metadata SET value = '44' WHERE key = 'schema_version'")
