"""cluster cost: budgets

Revision ID: p3_0002
Revises: p3_0001
Create Date: 2026-12-31 15:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "p3_0002"
down_revision: str | None = "p3_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "cost_budgets",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("cluster_id", sa.String(length=512), nullable=False),
        sa.Column("namespace", sa.String(length=253), nullable=True),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("monthly", sa.Float(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("created_by", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_cost_budgets_org_id", "cost_budgets", ["org_id"])
    op.create_index("ix_cost_budgets_cluster_id", "cost_budgets", ["cluster_id"])


def downgrade() -> None:
    op.drop_index("ix_cost_budgets_cluster_id", table_name="cost_budgets")
    op.drop_index("ix_cost_budgets_org_id", table_name="cost_budgets")
    op.drop_table("cost_budgets")
