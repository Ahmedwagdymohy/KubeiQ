"""never use the number of a deleted activity event again

SQLite gives a new row the highest number still in the table plus one, so after the activity log
was cleared it started at 1 again. The audit stream remembers its place by number and would have
skipped those events. Postgres never reuses them.

Revision ID: 0030
Revises: 0028
Create Date: 2026-12-26 09:00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0030"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _rebuild(autoincrement: bool) -> None:
    if op.get_bind().dialect.name != "sqlite":
        return
    with op.batch_alter_table(
        "audit_events", recreate="always", table_kwargs={"sqlite_autoincrement": autoincrement}
    ):
        pass


def upgrade() -> None:
    _rebuild(True)


def downgrade() -> None:
    _rebuild(False)
