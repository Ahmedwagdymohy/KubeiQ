"""cluster cost: right-sizing changes and the savings ledger

Revision ID: p3_0003
Revises: p3_0002
Create Date: 2026-12-31 16:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "p3_0003"
down_revision: str | None = "p3_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "cost_changes",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("cluster_id", sa.String(length=512), nullable=False),
        sa.Column("namespace", sa.String(length=253), nullable=False),
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=253), nullable=False),
        sa.Column("summary", sa.String(length=500), nullable=False),
        sa.Column("edits", sa.JSON(), nullable=False),
        sa.Column("ops", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("monthly", sa.Float(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("healthy_before", sa.Boolean(), nullable=False),
        sa.Column("username", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("watch_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_by", sa.String(length=255), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_cost_changes_org_id", "cost_changes", ["org_id"])
    op.create_index("ix_cost_changes_cluster_id", "cost_changes", ["cluster_id"])
    op.create_index("ix_cost_changes_status", "cost_changes", ["status"])


def downgrade() -> None:
    op.drop_index("ix_cost_changes_status", table_name="cost_changes")
    op.drop_index("ix_cost_changes_cluster_id", table_name="cost_changes")
    op.drop_index("ix_cost_changes_org_id", table_name="cost_changes")
    op.drop_table("cost_changes")
