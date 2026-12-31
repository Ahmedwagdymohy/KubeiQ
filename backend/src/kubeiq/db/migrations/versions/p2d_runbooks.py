"""Runbooks: a team's own steps for a kind of problem (ADR 0058).

Revision ID: p2d_runbooks
Revises: p2d_security_quick_wins
"""

import sqlalchemy as sa
from alembic import op

revision = "p2d_runbooks"
down_revision = "p2d_security_quick_wins"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "runbooks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("match_kind", sa.String(16), nullable=False),
        sa.Column("match_value", sa.String(320), nullable=False),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("updated_by", sa.String(254), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_runbooks_match", "runbooks", ["org_id", "match_kind", "match_value"])


def downgrade() -> None:
    op.drop_index("ix_runbooks_match", table_name="runbooks")
    op.drop_table("runbooks")
