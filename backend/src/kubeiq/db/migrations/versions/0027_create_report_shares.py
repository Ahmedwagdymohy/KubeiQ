"""public links to incident reports

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-25 20:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "report_shares",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("cluster_id", sa.String(length=255), nullable=False),
        sa.Column("namespace", sa.String(length=255), nullable=True),
        sa.Column("investigation_id", sa.String(length=36), nullable=False),
        sa.Column("incident_id", sa.String(length=512), nullable=True),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("report", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_opened_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash", name="uq_report_shares_hash"),
    )
    op.create_index("ix_report_shares_user", "report_shares", ["user_id"])
    op.create_index("ix_report_shares_expires", "report_shares", ["expires_at"])


def downgrade() -> None:
    op.drop_index("ix_report_shares_expires", table_name="report_shares")
    op.drop_index("ix_report_shares_user", table_name="report_shares")
    op.drop_table("report_shares")
