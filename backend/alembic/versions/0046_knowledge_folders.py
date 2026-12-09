"""受控库目录及文件归属；旧文件保留在根目录。"""

import sqlalchemy as sa

from alembic import op

revision: str = "0046_knowledge_folders"
down_revision: str = "0045_document_review_digest"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """建立同库目录引用并兼容现有文件。"""
    op.create_table(
        "knowledge_folders",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("kb_id", sa.UUID(), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("parent_id", sa.UUID(), nullable=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("length(trim(name)) > 0", name="ck_knowledge_folders_name_nonempty"),
        sa.ForeignKeyConstraint(
            ["kb_id", "workspace_id"], ["knowledge_bases.id", "knowledge_bases.workspace_id"],
            name="fk_knowledge_folders_library", ondelete="CASCADE",
        ),
        sa.UniqueConstraint("id", "kb_id", "workspace_id", name="uq_knowledge_folders_scope"),
        sa.ForeignKeyConstraint(
            ["parent_id", "kb_id", "workspace_id"],
            ["knowledge_folders.id", "knowledge_folders.kb_id", "knowledge_folders.workspace_id"],
            name="fk_knowledge_folders_parent", ondelete="RESTRICT",
        ),
    )
    op.create_index(
        "uq_knowledge_folders_sibling", "knowledge_folders",
        ["kb_id", sa.text("coalesce(parent_id::text, '')"), sa.text("lower(name)")], unique=True,
    )
    op.add_column("knowledge_documents", sa.Column("folder_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        "fk_knowledge_documents_folder_scope", "knowledge_documents", "knowledge_folders",
        ["folder_id", "kb_id", "workspace_id"], ["id", "kb_id", "workspace_id"], ondelete="RESTRICT",
    )
    op.create_index("ix_knowledge_documents_kb_folder", "knowledge_documents", ["kb_id", "folder_id"])
    op.add_column("knowledge_edit_drafts", sa.Column("folder_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        "fk_knowledge_edit_drafts_folder", "knowledge_edit_drafts", "knowledge_folders",
        ["folder_id", "kb_id", "workspace_id"], ["id", "kb_id", "workspace_id"], ondelete="RESTRICT",
    )
    op.add_column("knowledge_bases", sa.Column("retrieval_top_k", sa.Integer(), server_default="5", nullable=False))
    op.add_column("knowledge_bases", sa.Column("retrieval_threshold", sa.Float(), server_default="0.2", nullable=False))
    op.create_check_constraint(
        op.f("ck_knowledge_bases_retrieval_top_k"), "knowledge_bases", "retrieval_top_k BETWEEN 1 AND 50",
    )
    op.create_check_constraint(
        op.f("ck_knowledge_bases_retrieval_threshold"), "knowledge_bases", "retrieval_threshold BETWEEN 0 AND 1",
    )
    op.execute("UPDATE system_metadata SET value = '46' WHERE key = 'schema_version'")


def downgrade() -> None:
    """仅回退目录结构，不删除文件或其原件。"""
    op.drop_constraint(op.f("ck_knowledge_bases_retrieval_threshold"), "knowledge_bases", type_="check")
    op.drop_constraint(op.f("ck_knowledge_bases_retrieval_top_k"), "knowledge_bases", type_="check")
    op.drop_column("knowledge_bases", "retrieval_threshold")
    op.drop_column("knowledge_bases", "retrieval_top_k")
    op.drop_index("ix_knowledge_documents_kb_folder", table_name="knowledge_documents")
    op.drop_constraint("fk_knowledge_edit_drafts_folder", "knowledge_edit_drafts", type_="foreignkey")
    op.drop_column("knowledge_edit_drafts", "folder_id")
    op.drop_constraint("fk_knowledge_documents_folder_scope", "knowledge_documents", type_="foreignkey")
    op.drop_column("knowledge_documents", "folder_id")
    op.drop_index("uq_knowledge_folders_sibling", table_name="knowledge_folders")
    op.drop_table("knowledge_folders")
    op.execute("UPDATE system_metadata SET value = '45' WHERE key = 'schema_version'")
