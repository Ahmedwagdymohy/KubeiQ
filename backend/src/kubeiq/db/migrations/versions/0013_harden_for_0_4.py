"""0.4.0 hardening: audit usernames as wide as users, org_id everywhere, saved alert state

Revision ID: 0013
Revises: 0010
Create Date: 2026-12-21 18:00:00

0011 and 0012 were never released: Cluster Security and the KubeiQ Agent landed after 0014.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ORG_TABLES = ("investigation_events", "assistant_messages", "auth_sessions", "project_members")


def upgrade() -> None:
    # A Google sign-in name is an email of up to 254 characters; 64 failed on Postgres.
    with op.batch_alter_table("audit_events") as batch:
        batch.alter_column(
            "username",
            existing_type=sa.String(length=64),
            type_=sa.String(length=254),
            existing_nullable=False,
        )
    for table in ORG_TABLES:
        with op.batch_alter_table(table) as batch:
            batch.add_column(
                sa.Column("org_id", sa.String(length=64), nullable=False, server_default="default")
            )
    op.create_table(
        "alert_states",
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("key", sa.String(length=512), nullable=False),
        sa.Column("alert", sa.JSON(), nullable=True),
        sa.Column("since", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_sent", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("org_id", "kind", "key"),
    )


def downgrade() -> None:
    op.drop_table("alert_states")
    for table in ORG_TABLES:
        with op.batch_alter_table(table) as batch:
            batch.drop_column("org_id")
    with op.batch_alter_table("audit_events") as batch:
        batch.alter_column(
            "username",
            existing_type=sa.String(length=254),
            type_=sa.String(length=64),
            existing_nullable=False,
        )
