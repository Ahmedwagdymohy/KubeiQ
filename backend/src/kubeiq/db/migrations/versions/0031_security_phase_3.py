"""security phase 3: scan schedules, one running scan per cluster, runtime alerts, alert outbox

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-25 21:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RUNNING = sa.text("status = 'running'")


def upgrade() -> None:
    with op.batch_alter_table("security_scans") as batch:
        batch.add_column(
            sa.Column("trigger", sa.String(length=16), nullable=False, server_default="manual")
        )
        batch.add_column(sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(
            sa.Column("detailed", sa.Boolean(), nullable=False, server_default=sa.true())
        )
    # The process that ran them is gone, and the index below allows one per cluster.
    op.execute(
        "UPDATE security_scans SET status = 'failed', step = NULL, finished_at = started_at, "
        "error = 'KubeiQ restarted during the scan' WHERE status = 'running'"
    )
    op.create_index(
        "uq_security_scans_running",
        "security_scans",
        ["org_id", "cluster_id"],
        unique=True,
        sqlite_where=_RUNNING,
        postgresql_where=_RUNNING,
    )
    op.create_table(
        "security_schedules",
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("cluster_id", sa.String(length=512), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("every", sa.Integer(), nullable=False),
        sa.Column("hour", sa.Integer(), nullable=False),
        sa.Column("weekday", sa.Integer(), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("note_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_by", sa.String(length=254), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("org_id", "cluster_id"),
    )
    op.create_table(
        "alert_outbox",
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("key", sa.String(length=255), nullable=False),
        sa.Column("alert", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("org_id", "key"),
    )
    with op.batch_alter_table("intake_alerts") as batch:
        batch.add_column(
            sa.Column("runtime", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch.add_column(sa.Column("events", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("triage_state", sa.String(length=16), nullable=True))
        batch.add_column(sa.Column("triage", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("triaged_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("intake_alerts") as batch:
        for name in ("triaged_at", "triage", "triage_state", "events", "runtime"):
            batch.drop_column(name)
    op.drop_table("alert_outbox")
    op.drop_table("security_schedules")
    op.drop_index("uq_security_scans_running", table_name="security_scans")
    with op.batch_alter_table("security_scans") as batch:
        for name in ("detailed", "heartbeat_at", "trigger"):
            batch.drop_column(name)
