"""MCP sources: what the agent may send in a call's arguments

Sources that exist get "identifiers", the careful side: names, namespaces, kinds and times,
no text read in a cluster. An admin can change it per source.

Revision ID: p2f3_mcp_source_mode
Revises: p2d_runbooks
Create Date: 2026-12-31 20:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "p2f3_mcp_source_mode"
down_revision: str | None = "p2d_runbooks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "mcp_sources",
        sa.Column(
            "argument_mode", sa.String(length=16), nullable=False, server_default="identifiers"
        ),
    )


def downgrade() -> None:
    with op.batch_alter_table("mcp_sources") as batch:
        batch.drop_column("argument_mode")
