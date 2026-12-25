"""custom roles, and several roles in one project through several company groups

Revision ID: 0032
Revises: 0030
Create Date: 2026-12-25 22:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0032"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BUILT_IN = ("viewer", "editor")


def _rebuild_group_memberships(*key: str, keep_custom: bool) -> None:
    """Another primary key. A new table on both databases: SQLite cannot change one in place."""
    columns: list[sa.ColumnClause[str]] = [
        sa.column(c) for c in ("project_id", "user_id", "org_id", "role")
    ]
    found = op.get_bind().execute(sa.select(*columns).select_from(sa.table("group_memberships")))
    rows = [dict(row) for row in found.mappings()]
    if not keep_custom:  # one role each again: editor when there is one
        rows.sort(key=lambda r: r["role"] == "editor")
        one = {(r["project_id"], r["user_id"]): r for r in rows if r["role"] in BUILT_IN}
        rows = list(one.values())
    op.drop_table("group_memberships")
    table = op.create_table(
        "group_memberships",
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint(*key),
    )
    op.create_index("ix_group_memberships_user_id", "group_memberships", ["user_id"])
    if rows:
        op.bulk_insert(table, rows)


def upgrade() -> None:
    op.create_table(
        "roles",
        sa.Column("id", sa.String(length=16), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=40), nullable=False),
        sa.Column("permissions", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "name", name="uq_roles_org_name"),
    )
    _rebuild_group_memberships("project_id", "user_id", "role", keep_custom=True)


def downgrade() -> None:
    _rebuild_group_memberships("project_id", "user_id", keep_custom=False)
    # Before custom roles, every role but "editor" was taken for a viewer: that can be more.
    members = sa.table("project_members", sa.column("role", sa.String()))
    op.execute(sa.delete(members).where(members.c.role.not_in(BUILT_IN)))
    op.drop_table("roles")
