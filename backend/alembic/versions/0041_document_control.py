"""增加原生受控库、版本审批和发行凭证。"""

import sqlalchemy as sa

from alembic import op

revision: str = "0041_document_control"
down_revision: str = "0040_knowledge_replay"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """保留旧库语义，并为新受控库启用工作流记录。"""
    op.add_column("knowledge_bases", sa.Column("control_kind", sa.String(16)))
    op.add_column(
        "knowledge_bases", sa.Column("control_owner", sa.String(100), nullable=False, server_default=""),
    )
    op.create_check_constraint(
        op.f("ck_knowledge_bases_controlled_library"), "knowledge_bases",
        "(control_kind IS NULL AND control_owner = '') OR "
        "(control_kind IS NOT NULL AND control_kind IN ('department', 'project') AND backend = 'native' "
        "AND length(trim(control_owner)) > 0)",
    )
    op.create_index(
        "uq_knowledge_bases_control_name", "knowledge_bases", ["workspace_id", "control_kind", sa.text("lower(name)")],
        unique=True, postgresql_where=sa.text("control_kind IS NOT NULL"),
    )
    op.create_table(
        "document_control_revisions",
        sa.Column("document_id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("reviewer_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("comment", sa.Text(), nullable=False, server_default=""),
        sa.Column("expected_current_id", sa.Uuid()),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('review','returned','approved','released','superseded')",
            name=op.f("ck_document_control_revisions_status"),
        ),
        sa.UniqueConstraint("document_id", "workspace_id", name="uq_document_control_revisions_document_workspace"),
        sa.ForeignKeyConstraint(
            ["document_id", "workspace_id"], ["knowledge_documents.id", "knowledge_documents.workspace_id"],
            name="fk_document_control_revisions_document", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["expected_current_id", "workspace_id"], ["knowledge_documents.id", "knowledge_documents.workspace_id"],
            name="fk_document_control_revisions_baseline",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "reviewer_id"], ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_revisions_reviewer",
        ),
    )
    op.create_index(
        "ix_document_control_revisions_pending", "document_control_revisions",
        ["workspace_id", "reviewer_id", "status"],
    )
    op.create_table(
        "document_control_issues",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("id", "workspace_id", name="uq_document_control_issues_id_workspace"),
        sa.UniqueConstraint("document_id", name="uq_document_control_issues_document"),
        sa.ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["document_control_revisions.document_id", "document_control_revisions.workspace_id"],
            name="fk_document_control_issues_revision", ondelete="CASCADE",
        ),
    )
    op.create_table(
        "document_control_receipts",
        sa.Column("issue_id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(
            ["issue_id", "workspace_id"], ["document_control_issues.id", "document_control_issues.workspace_id"],
            name="fk_document_control_receipts_issue", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "user_id"], ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_receipts_member",
        ),
    )
    op.create_index("ix_document_control_receipts_inbox", "document_control_receipts", ["workspace_id", "user_id"])
    op.create_table(
        "document_control_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(16), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reviewer_id", sa.Uuid()),
        sa.Column("expected_current_id", sa.Uuid()),
        sa.Column("issue_id", sa.Uuid()),
        sa.Column("comment", sa.Text()),
        sa.CheckConstraint(
            "event_type IN ('submitted', 'approved', 'returned', 'released', 'replaced', 'acknowledged')",
            name=op.f("ck_document_control_events_event_type"),
        ),
        sa.ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["document_control_revisions.document_id", "document_control_revisions.workspace_id"],
            name="fk_document_control_events_revision", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "actor_id"], ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_document_control_events_actor",
        ),
    )
    op.create_index(
        "ix_document_control_events_document", "document_control_events", ["document_id", "occurred_at", "id"],
    )
    op.execute("UPDATE system_metadata SET value = '41' WHERE key = 'schema_version'")


def downgrade() -> None:
    """受控资料存在时停止回退，避免旧应用绕过审批。"""
    op.execute(
        """DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM knowledge_bases WHERE control_kind IS NOT NULL) THEN
            RAISE EXCEPTION 'Controlled libraries must remain protected by a compatible application';
        END IF;
        END $$"""
    )
    op.drop_table("document_control_events")
    op.drop_table("document_control_receipts")
    op.drop_table("document_control_issues")
    op.drop_table("document_control_revisions")
    op.drop_index("uq_knowledge_bases_control_name", table_name="knowledge_bases")
    op.drop_constraint(op.f("ck_knowledge_bases_controlled_library"), "knowledge_bases", type_="check")
    op.drop_column("knowledge_bases", "control_owner")
    op.drop_column("knowledge_bases", "control_kind")
    op.execute("UPDATE system_metadata SET value = '40' WHERE key = 'schema_version'")
