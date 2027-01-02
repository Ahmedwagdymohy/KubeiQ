"""Pull requests KubeiQ opened with a fix (ADR 0051)

Revision ID: p2_0002
Revises: p2_0001
Create Date: 2026-12-31 16:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "p2_0002"
down_revision: str | None = "p2_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "fix_pull_requests",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("investigation_id", sa.String(length=36), nullable=True),
        sa.Column("incident_id", sa.String(length=512), nullable=True),
        sa.Column("cluster_id", sa.String(length=255), nullable=False),
        sa.Column("namespace", sa.String(length=253), nullable=False),
        sa.Column("target", sa.String(length=512), nullable=False),
        sa.Column("connection_id", sa.String(length=36), nullable=True),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("host", sa.String(length=253), nullable=False),
        sa.Column("repo", sa.String(length=512), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("branch", sa.String(length=255), nullable=False),
        sa.Column("base", sa.String(length=255), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=True),
        sa.Column("username", sa.String(length=254), nullable=False),
        sa.Column("automatic", sa.Boolean(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("merged_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["investigation_id"], ["investigations.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_fix_pull_requests_org_id", "fix_pull_requests", ["org_id"])
    op.create_index(
        "ix_fix_pull_requests_incident", "fix_pull_requests", ["investigation_id", "incident_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_fix_pull_requests_incident", table_name="fix_pull_requests")
    op.drop_index("ix_fix_pull_requests_org_id", table_name="fix_pull_requests")
    op.drop_table("fix_pull_requests")
