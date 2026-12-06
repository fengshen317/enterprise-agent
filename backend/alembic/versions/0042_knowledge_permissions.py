"""为受控知识库增加独立访问范围、组和业务角色。"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "0042_knowledge_permissions"
down_revision: str = "0041_document_control"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """保留旧库的共享语义，显式配置库时才应用新的角色规则。"""
    op.add_column(
        "knowledge_bases", sa.Column("access_scope", sa.String(16), nullable=False, server_default="workspace"),
    )
    op.add_column(
        "knowledge_bases", sa.Column("permissions_revision", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("knowledge_bases", sa.Column("control_group_id", sa.Uuid()))
    op.add_column(
        "knowledge_documents", sa.Column("enforce_edit_baseline", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.add_column("knowledge_documents", sa.Column("edit_baseline_id", sa.Uuid()))
    op.add_column("knowledge_documents", sa.Column("editor_user_ids", JSONB(), nullable=False, server_default="[]"))
    op.create_table(
        "knowledge_member_groups",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.UniqueConstraint("id", "workspace_id", name="uq_knowledge_member_groups_workspace"),
        sa.UniqueConstraint("workspace_id", "kind", "name", name="uq_knowledge_member_groups_name"),
        sa.CheckConstraint("kind IN ('department', 'project')", name=op.f("ck_knowledge_member_groups_kind")),
    )
    op.create_foreign_key(
        "fk_knowledge_bases_control_group", "knowledge_bases", "knowledge_member_groups",
        ["control_group_id", "workspace_id"], ["id", "workspace_id"],
    )
    op.create_table(
        "knowledge_permission_audits",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("target_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("details", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_knowledge_permission_audits_workspace", "knowledge_permission_audits", [
        "workspace_id", "created_at", "id",
    ])
    op.create_table(
        "knowledge_group_members",
        sa.Column("group_id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["group_id", "workspace_id"], ["knowledge_member_groups.id", "knowledge_member_groups.workspace_id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "user_id"], ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_knowledge_group_members_user", "knowledge_group_members", ["workspace_id", "user_id", "group_id"],
    )
    op.create_table(
        "knowledge_library_grants",
        sa.Column("kb_id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("subject_type", sa.String(8), primary_key=True),
        sa.Column("subject_id", sa.Uuid(), primary_key=True),
        sa.Column("role", sa.String(16), primary_key=True),
        sa.ForeignKeyConstraint(
            ["kb_id", "workspace_id"], ["knowledge_bases.id", "knowledge_bases.workspace_id"], ondelete="CASCADE",
        ),
        sa.CheckConstraint("subject_type IN ('user', 'group')", name=op.f("ck_knowledge_library_grants_subject_type")),
        sa.CheckConstraint(
            "role IN ('reader','contributor','reviewer','publisher','manager','history')",
            name=op.f("ck_knowledge_library_grants_role"),
        ),
    )
    op.execute("UPDATE system_metadata SET value = '42' WHERE key = 'schema_version'")


def downgrade() -> None:
    """仅在没有授权及冻结元数据时恢复旧版字段集。"""
    op.execute(
        """DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM knowledge_bases WHERE permissions_revision > 0)
            OR EXISTS (SELECT 1 FROM knowledge_member_groups)
            OR EXISTS (SELECT 1 FROM knowledge_documents WHERE enforce_edit_baseline) THEN
            RAISE EXCEPTION 'Knowledge permissions and editor baselines require a compatible application';
        END IF;
        END $$"""
    )
    op.drop_table("knowledge_library_grants")
    op.drop_table("knowledge_permission_audits")
    op.drop_table("knowledge_group_members")
    op.drop_constraint("fk_knowledge_bases_control_group", "knowledge_bases", type_="foreignkey")
    op.drop_table("knowledge_member_groups")
    op.drop_column("knowledge_documents", "editor_user_ids")
    op.drop_column("knowledge_documents", "edit_baseline_id")
    op.drop_column("knowledge_documents", "enforce_edit_baseline")
    op.drop_column("knowledge_bases", "permissions_revision")
    op.drop_column("knowledge_bases", "control_group_id")
    op.drop_column("knowledge_bases", "access_scope")
    op.execute("UPDATE system_metadata SET value = '41' WHERE key = 'schema_version'")
