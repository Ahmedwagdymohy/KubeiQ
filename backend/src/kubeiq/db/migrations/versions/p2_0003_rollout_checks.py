"""Rollouts and what KubeiQ concluded about them (ADR 0052)

Revision ID: p2_0003
Revises: p2_0002
Create Date: 2026-12-31 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "p2_0003"
down_revision: str | None = "p2_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "rollout_checks",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("cluster_id", sa.String(length=255), nullable=False),
        sa.Column("namespace", sa.String(length=255), nullable=False),
        sa.Column("workload", sa.String(length=512), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("verdict", sa.String(length=16), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("change", sa.JSON(), nullable=False),
        sa.Column("failing_before", sa.Boolean(), nullable=False),
        sa.Column("commented", sa.Boolean(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "org_id", "cluster_id", "workload", "at", name="uq_rollout_checks_rollout"
        ),
    )
    op.create_index(
        "ix_rollout_checks_cluster_at", "rollout_checks", ["org_id", "cluster_id", "at"]
    )


def downgrade() -> None:
    op.drop_index("ix_rollout_checks_cluster_at", table_name="rollout_checks")
    op.drop_table("rollout_checks")
