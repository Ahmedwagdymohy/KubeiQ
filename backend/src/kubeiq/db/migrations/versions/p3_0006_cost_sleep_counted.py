"""cluster cost: up to when a sleeping namespace's saving was counted

Revision ID: p3_0006
Revises: p3_0005
Create Date: 2026-12-31 23:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "p3_0006"
down_revision: str | None = "p3_0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("cost_sleeps", sa.Column("counted_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("cost_sleeps", "counted_at")
