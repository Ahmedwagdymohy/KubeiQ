"""Log sources: the cluster label's value per cluster (ADR 0056, amended).

Rows that exist keep NULL here. One that names exactly one cluster goes on working as it was. One
that covers several clusters, or every cluster, answers for none until an admin gives the label
and each cluster's value: which value belongs to which cluster cannot be known from the row.

Revision ID: p2f2_log_source_clusters
Revises: p2d_runbooks
"""

import sqlalchemy as sa
from alembic import op

revision = "p2f2_log_source_clusters"
down_revision = "p2d_runbooks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("log_sources", sa.Column("cluster_values", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("log_sources", "cluster_values")
