"""chat bot: link codes and limits in the database, who a linked account is

Revision ID: p1_03
Revises: p1_02
Create Date: 2026-12-31 20:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "p1_03"
down_revision: str | None = "p1_02"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "chat_identities", sa.Column("kubeiq_user_id", sa.String(length=36), nullable=True)
    )
    op.add_column("chat_identities", sa.Column("name", sa.String(length=80), nullable=True))
    op.create_table(
        "chat_link_codes",
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("kubeiq_user_id", sa.String(length=36), nullable=False),
        sa.Column("username", sa.String(length=254), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("code_hash"),
    )
    op.create_table(
        "chat_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("key", sa.String(length=160), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_chat_events_counted", "chat_events", ["org_id", "kind", "key", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_chat_events_counted", table_name="chat_events")
    op.drop_table("chat_events")
    op.drop_table("chat_link_codes")
    op.drop_column("chat_identities", "name")
    op.drop_column("chat_identities", "kubeiq_user_id")
