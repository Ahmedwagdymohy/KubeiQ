"""log sources: Loki, Elasticsearch and OpenSearch

Revision ID: p2c_log_sources
Revises: p2_0003
Create Date: 2026-12-31 14:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "p2c_log_sources"
down_revision: str | None = "p2_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "log_sources",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("url", sa.String(length=2000), nullable=False),
        sa.Column("auth", sa.String(length=16), nullable=False),
        sa.Column("username", sa.String(length=255), nullable=True),
        sa.Column("secret", sa.Text(), nullable=True),
        sa.Column("tenant", sa.String(length=150), nullable=True),
        sa.Column("index_pattern", sa.String(length=1300), nullable=True),
        sa.Column("clusters", sa.JSON(), nullable=False),
        sa.Column("fields", sa.JSON(), nullable=False),
        sa.Column("cluster_field", sa.String(length=255), nullable=True),
        sa.Column("cluster_value", sa.String(length=253), nullable=True),
        sa.Column("ca_cert", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(length=254), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "name", name="uq_log_sources_org_name"),
    )
    op.create_index("ix_log_sources_org_id", "log_sources", ["org_id"])


def downgrade() -> None:
    op.drop_index("ix_log_sources_org_id", table_name="log_sources")
    op.drop_table("log_sources")
