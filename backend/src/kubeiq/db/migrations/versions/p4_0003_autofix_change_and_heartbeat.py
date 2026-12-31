"""automatic fixes: the exact change of a run, and a heartbeat

Revision ID: p4_0003
Revises: p4_0002
Create Date: 2026-12-31 17:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "p4_0003"
down_revision: str | None = "p4_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("autofix_runs", sa.Column("change", sa.Text(), nullable=True))
    op.add_column(
        "autofix_runs", sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("autofix_runs", "heartbeat_at")
    op.drop_column("autofix_runs", "change")
