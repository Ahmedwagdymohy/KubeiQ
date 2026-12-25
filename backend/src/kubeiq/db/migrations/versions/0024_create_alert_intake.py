"""alert intake: sources, the alerts they delivered, and who started an investigation

Revision ID: 0024
Revises: 0018
Create Date: 2026-12-25 15:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0024"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("investigations", sa.Column("origin", sa.String(length=64), nullable=True))
    op.create_table(
        "alert_sources",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("secret_hash", sa.String(length=64), nullable=False),
        sa.Column("hint", sa.String(length=8), nullable=False),
        sa.Column("signing_secret", sa.Text(), nullable=True),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("mapping", sa.JSON(), nullable=False),
        sa.Column("use_model", sa.Boolean(), nullable=False),
        sa.Column("created_by", sa.String(length=254), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_refused_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_refusal", sa.String(length=255), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "name", name="uq_alert_sources_org_name"),
    )
    op.create_table(
        "intake_alerts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("source_id", sa.String(length=36), nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("severity", sa.String(length=32), nullable=True),
        sa.Column("labels", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("event_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("first_seen", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.Column("cluster_id", sa.String(length=512), nullable=True),
        sa.Column("namespace", sa.String(length=255), nullable=True),
        sa.Column("target_kind", sa.String(length=32), nullable=True),
        sa.Column("target", sa.String(length=255), nullable=True),
        sa.Column("workload", sa.String(length=512), nullable=True),
        sa.Column("root_cause", sa.Text(), nullable=True),
        sa.Column("investigation_id", sa.String(length=36), nullable=True),
        sa.Column("incident_id", sa.String(length=36), nullable=True),
        sa.Column("investigated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("posted_key", sa.String(length=1024), nullable=True),
        sa.Column("posted_title", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["source_id"], ["alert_sources.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source_id", "key", name="uq_intake_alerts_key"),
    )
    op.create_index("ix_intake_alerts_seen", "intake_alerts", ["org_id", "last_seen"])
    op.create_index("ix_intake_alerts_state", "intake_alerts", ["state"])
    op.create_index("ix_intake_alerts_investigation", "intake_alerts", ["investigation_id"])


def downgrade() -> None:
    op.drop_index("ix_intake_alerts_investigation", table_name="intake_alerts")
    op.drop_index("ix_intake_alerts_state", table_name="intake_alerts")
    op.drop_index("ix_intake_alerts_seen", table_name="intake_alerts")
    op.drop_table("intake_alerts")
    op.drop_table("alert_sources")
    with op.batch_alter_table("investigations") as batch:
        batch.drop_column("origin")
