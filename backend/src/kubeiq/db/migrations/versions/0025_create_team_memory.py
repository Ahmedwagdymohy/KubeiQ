"""team memory: how incidents ended, and what the AI concluded

Revision ID: 0025
Revises: 0022
Create Date: 2026-12-25 16:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "incident_memories",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("cluster_id", sa.String(length=255), nullable=False),
        sa.Column("namespace", sa.String(length=255), nullable=True),
        sa.Column("workload", sa.String(length=512), nullable=False),
        sa.Column("signature", sa.String(length=64), nullable=False),
        sa.Column("pattern", sa.String(length=64), nullable=False),
        sa.Column("type", sa.String(length=64), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("incident_id", sa.String(length=36), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("came_back", sa.Boolean(), nullable=False),
        sa.Column("steps", sa.JSON(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("note_by", sa.String(length=254), nullable=True),
        sa.Column("note_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("incident_id", name="uq_incident_memories_incident"),
    )
    op.create_index(
        "ix_incident_memories_signature", "incident_memories", ["cluster_id", "signature"]
    )
    op.create_index("ix_incident_memories_pattern", "incident_memories", ["pattern"])
    op.create_index("ix_incident_memories_resolved", "incident_memories", ["resolved_at"])
    op.create_table(
        "ai_conclusions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("cluster_id", sa.String(length=255), nullable=False),
        sa.Column("namespace", sa.String(length=255), nullable=True),
        sa.Column("workload", sa.String(length=512), nullable=False),
        sa.Column("signature", sa.String(length=64), nullable=False),
        sa.Column("type", sa.String(length=64), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("source_id", sa.String(length=36), nullable=False),
        sa.Column("occasion", sa.String(length=36), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("dismissed", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source_id", "signature", name="uq_ai_conclusions_source"),
    )
    op.create_index("ix_ai_conclusions_signature", "ai_conclusions", ["cluster_id", "signature"])
    op.create_index("ix_ai_conclusions_at", "ai_conclusions", ["at"])


def downgrade() -> None:
    op.drop_table("ai_conclusions")
    op.drop_table("incident_memories")
