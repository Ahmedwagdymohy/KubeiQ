"""AI in Settings: the saved model connections, which one does what, and the limits (ADR 0026).

Connections are rows in ``ai_connections``; the choices are the document "ai" in
``app_settings``. The model set in the environment is a connection too, with a fixed id: it can
be used and tested, not edited. Keys are encrypted and write-only.
"""

import asyncio
import time
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.agent import budget, prices
from kubeiq.agent.connection import Connection, Task
from kubeiq.agent.llm import LiteLLMClient, LLMError, check_endpoint
from kubeiq.core.config import Settings, get_settings
from kubeiq.db.models import DEFAULT_ORG, AIConnection
from kubeiq.settings import repository
from kubeiq.settings.crypto import SecretError, decrypt, encrypt
from kubeiq.settings.models import (
    AISettingsIn,
    AISettingsOut,
    ConnectionIn,
    ConnectionOut,
    TestResult,
)
from kubeiq.settings.providers import BY_ID, SERVER_IDENTITY, litellm_model
from kubeiq.settings.service import registry_lookup

ENVIRONMENT = "environment"
MAX_CONNECTIONS = 20
KEY_AGAIN = "Enter the key again. The saved one was given for another provider or endpoint"


class AIError(ValueError):
    """Something an admin entered that cannot be saved; the text is for them."""


class Choices(BaseModel):
    """What is saved besides the connections. An id that no longer exists counts as unset."""

    enabled: bool = True
    default_id: str | None = None
    investigation_id: str | None = None  # None: the default
    simple_id: str | None = None  # None: the default
    fallback: bool = False
    max_incidents: int = Field(ge=0)
    max_steps: int = Field(ge=1)
    daily_tokens: int = Field(ge=0)
    daily_cost: float = Field(ge=0)

    def pick(self, task: Task, available: set[str]) -> tuple[str | None, str | None]:
        """The one place that decides which connection does a task: (its id, the fallback's id).

        Reading text that is already collected is simple work. Whatever calls tools or writes a
        fix needs the strong model.
        """
        if not self.enabled:
            return None, None
        default = self.default(available)
        chosen = self.simple_id if task in SIMPLE else self.investigation_id
        if chosen not in available:
            chosen = default
        return chosen, default if self.fallback and chosen != default else None

    def default(self, available: set[str]) -> str | None:
        """The admin's choice, else the environment's model as before any choice was made."""
        return next((i for i in (self.default_id, ENVIRONMENT) if i in available), None)


SIMPLE = {Task.LOGS, Task.SECURITY_SUMMARY, Task.ALERT}


async def load(session: AsyncSession, base: Settings) -> Choices:
    defaults = {
        "max_incidents": base.agent_max_incidents,
        "max_steps": base.agent_max_steps,
        "daily_tokens": base.llm_daily_tokens,
        "daily_cost": base.llm_daily_cost,
    }
    return Choices(**defaults | (await repository.get_value(session, repository.AI_KEY) or {}))


async def rows(session: AsyncSession, org_id: str = DEFAULT_ORG) -> list[AIConnection]:
    query = (
        select(AIConnection)
        .where(AIConnection.org_id == org_id)
        .order_by(AIConnection.created_at, AIConnection.id)
    )
    return list((await session.scalars(query)).all())


def _ready(row: AIConnection) -> Connection:
    key, problem = None, None
    try:
        key = SecretStr(decrypt(row.api_key)) if row.api_key else None
    except SecretError as exc:  # one lost key must not take the other connections down
        problem = str(exc)
    return Connection(
        id=row.id,
        name=row.name,
        model=litellm_model(row.provider, row.model),
        api_base=row.api_base,
        api_version=row.api_version,
        api_key=key,
        problem=problem,
    )


def _environment(base: Settings) -> Connection | None:
    if not base.llm_model:
        return None
    return Connection(
        id=ENVIRONMENT,
        name="Server environment",
        model=base.llm_model,
        api_base=base.llm_api_base,
        api_version=base.llm_api_version,
        api_key=base.llm_api_key,
        saved=False,
    )


async def connections(session: AsyncSession, base: Settings) -> dict[str, Connection]:
    """Every connection that can be used, by id."""
    found = [_ready(row) for row in await rows(session)]
    environment = _environment(base)
    return {c.id: c for c in ([environment] if environment else []) + found}


def limits(base: Settings, choices: Choices) -> Settings:
    """The environment's settings with the saved limits on top."""
    return base.model_copy(
        update={
            "agent_max_incidents": choices.max_incidents,
            "agent_max_steps": choices.max_steps,
            "llm_daily_tokens": choices.daily_tokens,
            "llm_daily_cost": choices.daily_cost,
        }
    )


async def effective_settings(session: AsyncSession, base: Settings) -> Settings:
    """What an investigation runs with: the limits in use, ``llm_model`` (the investigations'
    model, or None when AI is off) and whether registries may be asked."""
    choices = await load(session, base)
    available = await connections(session, base)
    chosen, _ = choices.pick(Task.INVESTIGATION, set(available))
    model = available[chosen].model if chosen else None
    lookup = await registry_lookup(session, base)
    return limits(base, choices).model_copy(update={"llm_model": model, "registry_lookup": lookup})


# ---------- What Settings shows ----------


def _hint(key: SecretStr | None) -> str | None:
    """The last four characters, when that is only a small part of the key."""
    value = key.get_secret_value() if key else ""
    return value[-4:] if len(value) >= 12 else None


def _out(connection: Connection, row: AIConnection | None) -> ConnectionOut:
    return ConnectionOut(
        id=connection.id,
        name=connection.name,
        provider=row.provider if row else None,
        model=row.model if row else connection.model,
        litellm_model=connection.model,
        api_base=connection.api_base,
        api_version=connection.api_version,
        api_key_set=bool(row.api_key if row else connection.api_key),
        api_key_hint=_hint(connection.api_key) if row else None,
        price_known=prices.known(connection),
        problem=connection.problem,
    )


async def view(session: AsyncSession, base: Settings) -> AISettingsOut:
    choices = await load(session, base)
    available = await connections(session, base)
    saved = {row.id: row for row in await rows(session)}
    ids = set(available)
    await asyncio.to_thread(prices.litellm)  # slow the first time; keep the server answering
    active, _ = choices.pick(Task.INVESTIGATION, ids)
    simple, _ = choices.pick(Task.LOGS, ids)
    used = await budget.day_total(session)
    return AISettingsOut(
        **choices.model_dump(exclude={"default_id", "investigation_id", "simple_id"}),
        connections=[_out(c, saved.get(c.id)) for c in available.values()],
        default_id=choices.default(ids),
        investigation_id=choices.investigation_id if choices.investigation_id in ids else None,
        simple_id=choices.simple_id if choices.simple_id in ids else None,
        active_model=available[active].model if active else None,
        simple_model=available[simple].model if simple else None,
        tokens_today=used.tokens,
        cost_today=used.cost,
        unpriced_today=used.unpriced_tokens,
    )


# ---------- Saving ----------


async def _find(session: AsyncSession, connection_id: str) -> AIConnection:
    row = await session.get(AIConnection, connection_id)
    if row is None or row.org_id != DEFAULT_ORG:
        raise LookupError("Connection not found")
    return row


async def _checked(body: ConnectionIn, saved: AIConnection | None) -> dict[str, Any]:
    """The values to store, or ``AIError``. The key comes back encrypted."""
    provider = BY_ID.get(body.provider)
    if provider is None:
        raise AIError(f"Unknown provider '{body.provider}'")
    if provider.id in SERVER_IDENTITY and get_settings().hosted:
        raise AIError(
            f"KubeiQ Cloud cannot use {provider.label}: it signs in as the server it runs on. "
            "Choose a provider that takes an API key"
        )
    base = (body.api_base or "").strip().rstrip("/") or None
    if provider.needs_base and not base:
        raise AIError("Enter the endpoint")
    if base:
        try:
            parts = urlsplit(base)
        except ValueError:
            raise AIError("The endpoint is not a valid address") from None
        if parts.username or parts.password or parts.query or parts.fragment:
            raise AIError("The endpoint must be a plain address. Put the key in its own field")
        try:
            await check_endpoint(base)
        except LLMError as exc:
            raise AIError(str(exc)) from None
    typed = body.api_key.get_secret_value().strip() if body.api_key is not None else None
    key: str | None
    if typed is None and saved and saved.api_key:
        # A write-only key must not be readable by pointing it at another server.
        if (saved.provider, (saved.api_base or "").rstrip("/") or None) != (body.provider, base):
            raise AIError(KEY_AGAIN)
        key = saved.api_key
    else:
        key = encrypt(typed) if typed else None
    return {
        "provider": body.provider,
        "model": body.model.strip(),
        "api_base": base,
        "api_version": (body.api_version or "").strip() or None,
        "api_key": key,
    }


async def save_connection(
    session: AsyncSession, base: Settings, body: ConnectionIn, connection_id: str | None = None
) -> AIConnection:
    """Add a connection, or change one. The first one becomes the default when nothing else is."""
    row = await _find(session, connection_id) if connection_id else None
    existing = await rows(session)
    if row is None and len(existing) >= MAX_CONNECTIONS:
        raise AIError(f"Remove a connection first. There can be {MAX_CONNECTIONS}")
    name = body.name.strip()
    if name.lower() in {r.name.lower() for r in existing if r is not row}:
        raise AIError(f"There is already a connection named {name}")
    values = await _checked(body, row)
    if row is None:
        row = AIConnection()
        session.add(row)
    row.name = name
    for field, value in values.items():
        setattr(row, field, value)
    try:
        await session.commit()
    except IntegrityError as exc:  # added by someone else at the same moment
        await session.rollback()
        raise AIError(f"There is already a connection named {name}") from exc
    choices = await load(session, base)
    if choices.default(set(await connections(session, base))) is None:
        await _store(session, choices.model_copy(update={"default_id": row.id}))
    return row


async def remove_connection(session: AsyncSession, base: Settings, connection_id: str) -> str:
    """Returns the name of what was removed. Work it did goes to the default."""
    row = await _find(session, connection_id)
    choices = await load(session, base)
    others = set(await connections(session, base)) - {row.id}
    if choices.default_id == row.id and others:
        raise AIError("This is the default. Choose another default first")
    name = row.name
    await session.delete(row)
    gone = {
        field: None
        for field in ("default_id", "investigation_id", "simple_id")
        if getattr(choices, field) == connection_id
    }
    if gone:
        await _store(session, choices.model_copy(update=gone))  # commits the removal too
    await session.commit()
    return name


async def _store(session: AsyncSession, choices: Choices) -> None:
    await repository.put_value(session, repository.AI_KEY, choices.model_dump())


async def save_choices(session: AsyncSession, base: Settings, body: AISettingsIn) -> None:
    available = await connections(session, base)
    for chosen in (body.default_id, body.investigation_id, body.simple_id):
        if chosen is not None and chosen not in available:
            raise AIError("That connection no longer exists. Reload the page")
    choices = Choices(**body.model_dump())
    if choices.daily_cost and not choices.daily_tokens and choices.enabled:
        await asyncio.to_thread(prices.litellm)
        used = {i for task in Task for i in choices.pick(task, set(available)) if i}
        unknown = sorted(available[i].name for i in used if not prices.known(available[i]))
        if unknown:
            raise AIError(
                f"The price of {', '.join(unknown)} is not known, so a limit in money cannot "
                "count it. Set a daily token budget as well"
            )
    await _store(session, choices)


# ---------- Testing ----------


async def test_saved(session: AsyncSession, base: Settings, connection_id: str) -> TestResult:
    connection = (await connections(session, base)).get(connection_id)
    if connection is None:
        raise LookupError("Connection not found")
    return await _test(session, base, connection)


async def test_values(
    session: AsyncSession, base: Settings, body: ConnectionIn, connection_id: str | None
) -> TestResult:
    """Test what is in the form before it is saved. The saved key is used only for the same
    provider and endpoint."""
    row = await _find(session, connection_id) if connection_id else None
    values = await _checked(body, row)
    # The name is what Settings shows next to the tokens this test used.
    name = row.name if row else "Not saved yet"
    candidate = AIConnection(id=connection_id or "new", name=name, **values)
    return await _test(session, base, _ready(candidate))


async def _test(session: AsyncSession, base: Settings, connection: Connection) -> TestResult:
    settings = limits(base, await load(session, base))
    client = LiteLLMClient(
        settings.model_copy(update={"llm_max_retries": 0}), connection, Task.TEST
    )
    started = time.perf_counter()
    try:
        await client.complete([{"role": "user", "content": "Reply with the single word OK."}])
    except LLMError as exc:
        return TestResult(ok=False, model=client.model, message=str(exc))
    latency = int((time.perf_counter() - started) * 1000)
    return TestResult(ok=True, model=client.model, message="Connected", latency_ms=latency)
