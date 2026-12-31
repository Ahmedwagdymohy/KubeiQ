"""Git connections say which repositories and which clusters they are for (ADR 0051, amended).

A connection that listed no repositories becomes the "all repositories" choice, which only reads:
its permission to open pull requests is taken away. No connection lists a cluster yet, so none
is used until an admin picks the clusters. Also the namespaces whose GitOps apps are trusted,
per cluster (ADR 0050, amended).

Revision ID: p2f5_git_connection_scope
Revises: p2f3_mcp_source_mode
"""

import sqlalchemy as sa
from alembic import op

revision = "p2f5_git_connection_scope"
down_revision = "p2f3_mcp_source_mode"
branch_labels = None
depends_on = None

_connections = sa.table(
    "git_connections",
    sa.column("id", sa.String),
    sa.column("owners", sa.JSON),
    sa.column("all_repositories", sa.Boolean),
    sa.column("pull_requests", sa.Boolean),
)


def upgrade() -> None:
    op.add_column(
        "git_connections",
        sa.Column("all_repositories", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    for name in ("clusters", "namespaces"):
        op.add_column(
            "git_connections",
            sa.Column(name, sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
        )
    bind = op.get_bind()
    for row in bind.execute(sa.select(_connections.c.id, _connections.c.owners)).all():
        if not row.owners:
            bind.execute(
                sa.update(_connections)
                .where(_connections.c.id == row.id)
                .values(all_repositories=True, pull_requests=False)
            )
    op.create_table(
        "gitops_trusted_namespaces",
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("cluster_id", sa.String(512), nullable=False),
        sa.Column("namespaces", sa.JSON(), nullable=False),
        sa.Column("updated_by", sa.String(254), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("org_id", "cluster_id"),
    )


def downgrade() -> None:
    op.drop_table("gitops_trusted_namespaces")
    for name in ("namespaces", "clusters", "all_repositories"):
        op.drop_column("git_connections", name)
