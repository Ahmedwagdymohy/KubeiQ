"""automatic fixes: what is allowed per project, and every run

Revision ID: p4_0001
Revises: plans_0002
Create Date: 2026-12-31 10:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "p4_0001"
down_revision: str | None = "plans_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "autofix_policies",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("production", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("set_by", sa.String(length=254), nullable=False),
        sa.Column("set_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "project_id", "kind", name="uq_autofix_policies_kind"),
    )
    op.create_index("ix_autofix_policies_org_id", "autofix_policies", ["org_id"])
    op.create_table(
        "autofix_runs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("cluster_id", sa.String(length=255), nullable=False),
        sa.Column("namespace", sa.String(length=253), nullable=False),
        sa.Column("workload", sa.String(length=512), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("problem", sa.String(length=64), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("production", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("investigation_id", sa.String(length=36), nullable=True),
        sa.Column("fix_id", sa.String(length=36), nullable=True),
        sa.Column("decided_by", sa.String(length=254), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_autofix_runs_workload",
        "autofix_runs",
        ["org_id", "cluster_id", "workload", "created_at"],
    )
    op.create_index("ix_autofix_runs_status", "autofix_runs", ["org_id", "status"])


def downgrade() -> None:
    op.drop_index("ix_autofix_runs_status", table_name="autofix_runs")
    op.drop_index("ix_autofix_runs_workload", table_name="autofix_runs")
    op.drop_table("autofix_runs")
    op.drop_index("ix_autofix_policies_org_id", table_name="autofix_policies")
    op.drop_table("autofix_policies")
