"""metrics sources: where a cluster's Prometheus-compatible metrics are

Revision ID: p1_01
Revises: p2f5_git_connection_scope
Create Date: 2026-12-31 14:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "p1_01"
down_revision: str | None = "p2f5_git_connection_scope"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "metrics_sources",
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("cluster_id", sa.String(length=512), nullable=False),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("secret", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.String(length=254), nullable=True),
        sa.PrimaryKeyConstraint("org_id", "cluster_id"),
    )


def downgrade() -> None:
    op.drop_table("metrics_sources")
