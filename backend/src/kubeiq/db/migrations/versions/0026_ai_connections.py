"""several AI connections, what they use and what it costs

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-25 18:00:00
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_settings = sa.table(
    "app_settings",
    sa.column("org_id", sa.String),
    sa.column("key", sa.String),
    sa.column("value", sa.JSON),
)
_connections = sa.table(
    "ai_connections",
    sa.column("id", sa.String),
    sa.column("org_id", sa.String),
    sa.column("name", sa.String),
    sa.column("provider", sa.String),
    sa.column("model", sa.String),
    sa.column("api_base", sa.String),
    sa.column("api_version", sa.String),
    sa.column("api_key", sa.Text),
    sa.column("created_at", sa.DateTime(timezone=True)),
)
# The names the Settings page gave these providers when the model was saved.
_NAMES = {
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "openrouter": "OpenRouter",
    "azure": "Azure OpenAI",
    "bedrock": "AWS Bedrock",
    "gemini": "Google Gemini",
    "ollama": "Ollama",
    "custom": "Custom endpoint",
}
_CONNECTION = ("provider", "model", "api_base", "api_version", "api_key")


def upgrade() -> None:
    op.create_table(
        "ai_connections",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        # Text: what was saved before had no length limit.
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("api_base", sa.Text(), nullable=True),
        sa.Column("api_version", sa.Text(), nullable=True),
        sa.Column("api_key", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "name", name="uq_ai_connections_name"),
    )
    op.create_table(
        "model_usage_details",
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("day", sa.String(length=10), nullable=False),
        sa.Column("connection_id", sa.String(length=36), nullable=False),
        sa.Column("task", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=255), nullable=False),
        sa.Column("connection", sa.String(length=60), nullable=False),
        sa.Column("calls", sa.Integer(), nullable=False),
        sa.Column("fallbacks", sa.Integer(), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False),
        sa.Column("completion_tokens", sa.Integer(), nullable=False),
        sa.Column("cost", sa.Float(), nullable=False),
        sa.Column("unpriced_tokens", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("org_id", "day", "connection_id", "task", "model"),
    )
    op.create_table(
        "model_holds",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("day", sa.String(length=10), nullable=False),
        sa.Column("tokens", sa.Integer(), nullable=False),
        sa.Column("cost", sa.Float(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_model_holds_day", "model_holds", ["org_id", "day"])
    op.add_column("model_usage", sa.Column("cost", sa.Float(), server_default="0", nullable=False))
    op.add_column(
        "model_usage",
        sa.Column("unpriced_tokens", sa.Integer(), server_default="0", nullable=False),
    )
    # Nobody recorded what the days before this version cost: not known, never zero.
    op.execute("UPDATE model_usage SET unpriced_tokens = prompt_tokens + completion_tokens")
    op.add_column("investigations", sa.Column("cost", sa.Float(), nullable=True))
    for table in ("incident_messages", "assistant_messages"):
        op.add_column(table, sa.Column("model", sa.String(length=255), nullable=True))
        op.add_column(
            table, sa.Column("fell_back", sa.Boolean(), server_default=sa.false(), nullable=False)
        )
    _saved_model_to_connection()


def _saved_model_to_connection() -> None:
    """The one model saved in Settings becomes the first connection and the default. Its key
    moves as it is, still encrypted."""
    bind = op.get_bind()
    rows = bind.execute(sa.select(_settings).where(_settings.c.key == "ai")).all()
    for row in rows:
        old: dict[str, Any] = dict(row.value or {})
        new = {k: v for k, v in old.items() if k not in _CONNECTION}
        if (old.get("model") or "").strip():
            provider = old.get("provider") or "openai"
            new["default_id"] = str(uuid.uuid4())
            bind.execute(
                _connections.insert().values(
                    id=new["default_id"],
                    org_id=row.org_id,
                    name=_NAMES.get(provider, provider)[:60],
                    provider=provider,
                    model=old["model"].strip(),
                    api_base=old.get("api_base") or None,
                    api_version=old.get("api_version") or None,
                    api_key=old.get("api_key") or None,
                    created_at=datetime.now(UTC),
                )
            )
        _write(row.org_id, new)


def _write(org_id: str, value: dict[str, Any]) -> None:
    op.get_bind().execute(
        _settings.update()
        .where(_settings.c.org_id == org_id, _settings.c.key == "ai")
        .values(value=value)
    )


def downgrade() -> None:
    bind = op.get_bind()
    for row in bind.execute(sa.select(_settings).where(_settings.c.key == "ai")).all():
        value: dict[str, Any] = dict(row.value or {})
        found = bind.execute(
            sa.select(_connections).where(_connections.c.id == value.pop("default_id", None))
        ).first()
        if found is not None:  # the default goes back to being the one model
            value |= {name: getattr(found, name) for name in _CONNECTION}
        _write(row.org_id, value)
    for table in ("assistant_messages", "incident_messages"):
        op.drop_column(table, "fell_back")
        op.drop_column(table, "model")
    op.drop_column("investigations", "cost")
    op.drop_column("model_usage", "unpriced_tokens")
    op.drop_column("model_usage", "cost")
    op.drop_index("ix_model_holds_day", table_name="model_holds")
    op.drop_table("model_holds")
    op.drop_table("model_usage_details")
    op.drop_table("ai_connections")
