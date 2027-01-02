"""first sign-in of an admin invitation waits for an admin to confirm it

Revision ID: plans_0001
Revises: 0033
Create Date: 2026-12-31 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "plans_0001"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("external_identities", sa.Column("pending", sa.String(length=512), nullable=True))


def downgrade() -> None:
    op.drop_column("external_identities", "pending")
