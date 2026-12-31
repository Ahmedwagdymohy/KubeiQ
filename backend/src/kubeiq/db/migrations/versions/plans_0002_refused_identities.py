"""who was refused an invitation, and how its address was matched

Revision ID: plans_0002
Revises: plans_0001
Create Date: 2026-12-31 20:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "plans_0002"
down_revision: str | None = "plans_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "external_identities", sa.Column("matched_by", sa.String(length=16), nullable=True)
    )
    op.create_table(
        "refused_identities",
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("issuer", sa.String(length=512), nullable=False),
        sa.Column("subject", sa.String(length=256), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "issuer", "subject"),
    )


def downgrade() -> None:
    op.drop_table("refused_identities")
    op.drop_column("external_identities", "matched_by")
