"""Connected AI tools after review: old refresh tokens are recognised, where a tool returns to
is kept, and each person's review of a proposal is their own

Revision ID: p2f1_oauth
Revises: p2f2_log_source_clusters
"""

import sqlalchemy as sa
from alembic import op

revision = "p2f1_oauth"
down_revision = "p2f2_log_source_clusters"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("oauth_grants", sa.Column("family_hash", sa.String(64), nullable=True))
    op.add_column("oauth_grants", sa.Column("returns_to", sa.String(300), nullable=True))
    op.create_index("ix_oauth_grants_family_hash", "oauth_grants", ["family_hash"])
    op.add_column("fixes", sa.Column("proposal_id", sa.String(36), nullable=True))
    op.create_index("ix_fixes_proposal_id", "fixes", ["proposal_id"])


def downgrade() -> None:
    op.drop_index("ix_fixes_proposal_id", table_name="fixes")
    op.drop_column("fixes", "proposal_id")
    op.drop_index("ix_oauth_grants_family_hash", table_name="oauth_grants")
    op.drop_column("oauth_grants", "returns_to")
    op.drop_column("oauth_grants", "family_hash")
