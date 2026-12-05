"""把问答接续运行关联为同一条可恢复任务。"""

import sqlalchemy as sa

from alembic import op

revision: str = "0035"
down_revision: str = "0034"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """沿用现有问答和工具回执，仅保存稳定的任务关联。"""
    op.add_column("runs", sa.Column("work_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_runs_work_id_runs", "runs", "runs", ["work_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_runs_work_id_created_at", "runs", ["work_id", "created_at"])
    op.execute("UPDATE system_metadata SET value = '35' WHERE key = 'schema_version'")


def downgrade() -> None:
    """移除任务关联，保留原问答与工具回执。"""
    op.drop_index("ix_runs_work_id_created_at", table_name="runs")
    op.drop_constraint("fk_runs_work_id_runs", "runs", type_="foreignkey")
    op.drop_column("runs", "work_id")
    op.execute("UPDATE system_metadata SET value = '34' WHERE key = 'schema_version'")
