"""cluster cost: sleep schedules

Revision ID: p3_0004
Revises: p3_0003
Create Date: 2026-12-31 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "p3_0004"
down_revision: str | None = "p3_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "cost_sleeps",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("cluster_id", sa.String(length=512), nullable=False),
        sa.Column("namespace", sa.String(length=253), nullable=False),
        sa.Column("days", sa.JSON(), nullable=False),
        sa.Column("wake_at", sa.String(length=5), nullable=False),
        sa.Column("sleep_at", sa.String(length=5), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("state", sa.String(length=8), nullable=False),
        sa.Column("held", sa.JSON(), nullable=False),
        sa.Column("skipped", sa.JSON(), nullable=False),
        sa.Column("awake_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("asleep_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("hourly", sa.Float(), nullable=False),
        sa.Column("saved", sa.Float(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column("username", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "cluster_id", "namespace", name="uq_cost_sleeps_namespace"),
    )
    op.create_index("ix_cost_sleeps_org_id", "cost_sleeps", ["org_id"])
    op.create_index("ix_cost_sleeps_cluster_id", "cost_sleeps", ["cluster_id"])


def downgrade() -> None:
    op.drop_index("ix_cost_sleeps_cluster_id", table_name="cost_sleeps")
    op.drop_index("ix_cost_sleeps_org_id", table_name="cost_sleeps")
    op.drop_table("cost_sleeps")
