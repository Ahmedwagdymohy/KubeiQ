"""supply chain: trusted signers, signature checks, VEX statements

Revision ID: p4_0002
Revises: p4_0001
Create Date: 2026-12-31 14:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "p4_0002"
down_revision: str | None = "p4_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "supply_signers",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("images", sa.String(length=300), nullable=False),
        sa.Column("public_key", sa.Text(), nullable=True),
        sa.Column("identity", sa.String(length=500), nullable=True),
        sa.Column("issuer", sa.String(length=300), nullable=True),
        sa.Column("transparency_log", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_by", sa.String(length=254), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_supply_signers_org_id", "supply_signers", ["org_id"])
    op.create_table(
        "supply_checks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("cluster_id", sa.String(length=512), nullable=False),
        sa.Column("image", sa.String(length=500), nullable=False),
        sa.Column("digest", sa.String(length=80), nullable=True),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("signer", sa.String(length=80), nullable=True),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_supply_checks_cluster", "supply_checks", ["org_id", "cluster_id"])
    op.create_table(
        "vex_statements",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("document", sa.String(length=36), nullable=False),
        sa.Column("document_name", sa.String(length=300), nullable=False),
        sa.Column("author", sa.String(length=200), nullable=False),
        sa.Column("vulnerability", sa.String(length=64), nullable=False),
        sa.Column("product", sa.String(length=500), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("justification", sa.String(length=100), nullable=True),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column("uploaded_by", sa.String(length=254), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_vex_statements_vulnerability", "vex_statements", ["org_id", "vulnerability"]
    )


def downgrade() -> None:
    op.drop_index("ix_vex_statements_vulnerability", table_name="vex_statements")
    op.drop_table("vex_statements")
    op.drop_index("ix_supply_checks_cluster", table_name="supply_checks")
    op.drop_table("supply_checks")
    op.drop_index("ix_supply_signers_org_id", table_name="supply_signers")
    op.drop_table("supply_signers")
