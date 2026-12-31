"""cluster cost: leases for background work, and what a change and a schedule remember

Revision ID: p3_0005
Revises: p3_0004
Create Date: 2026-12-31 20:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "p3_0005"
down_revision: str | None = "p3_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "cost_leases",
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("holder", sa.String(length=64), nullable=False),
        sa.Column("until", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("name"),
    )
    op.add_column("cost_changes", sa.Column("template_hash", sa.String(length=64), nullable=True))
    op.add_column(
        "cost_changes", sa.Column("saved", sa.Float(), nullable=False, server_default="0")
    )
    op.add_column(
        "cost_changes", sa.Column("accrued_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "cost_sleeps", sa.Column("runs", sa.Integer(), nullable=False, server_default="0")
    )


def downgrade() -> None:
    op.drop_column("cost_sleeps", "runs")
    op.drop_column("cost_changes", "accrued_at")
    op.drop_column("cost_changes", "saved")
    op.drop_column("cost_changes", "template_hash")
    op.drop_table("cost_leases")
