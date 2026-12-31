"""The live stream: every new event to an HTTPS receiver, to the app's log, or both.

Nothing here runs in the request that makes an event. A loop per destination reads the table after
the number of the last event that arrived, which is stored after every delivery. So a restart or a
receiver that is down loses nothing; an event can arrive twice, and its ``id`` tells.
"""

import asyncio
import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from typing import Any, Literal, get_args

from loguru import logger
from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import plan
from kubeiq.db.models import DEFAULT_ORG, AppSetting, AuditEvent
from kubeiq.db.session import get_sessionmaker
from kubeiq.notifications.channels import SendError
from kubeiq.settings import repository
from kubeiq.settings.crypto import SecretError, decrypt
from kubeiq_ee.audit import otlp, webhook
from kubeiq_ee.audit.background import Loop
from kubeiq_ee.audit.events import STREAM, Event, newest_id, prepare, settled_id

Destination = Literal["webhook", "log"]
DESTINATIONS: tuple[Destination, ...] = get_args(Destination)

KEY = "audit_stream"
EVERY = 2.0  # seconds between looks for new events
BATCH = 100
FIRST_RETRY, LAST_RETRY = 5.0, 300.0

Send = Callable[[str, str, bytes], None]


Format = Literal["kubeiq", "otlp"]


class Config(BaseModel):
    webhook: bool = False
    log: bool = False
    format: Format = "kubeiq"  # otlp: an OpenTelemetry log request per event
    url: str | None = None  # encrypted: some receivers put their key in the address
    secret: str | None = None  # encrypted
    host: str | None = None  # the only part of the address that is shown


class Place(BaseModel):
    """How far one destination is. Kept apart from the config: only its loop writes it."""

    cursor: int
    delivered_at: datetime | None = None
    error: str | None = None
    failing_since: datetime | None = None


def _place_key(to: Destination) -> str:
    return f"{KEY}.{to}"


async def load(session: AsyncSession) -> Config:
    return Config(**(await repository.get_value(session, KEY) or {}))


async def place(session: AsyncSession, to: Destination) -> Place | None:
    value = await repository.get_value(session, _place_key(to))
    return Place(**value) if value else None


async def save(session: AsyncSession, config: Config) -> None:
    """A destination that is new starts with the next event; one that was off continues where it
    stopped, so turning it off for a while leaves no gap."""
    head = await newest_id(session)
    for to in DESTINATIONS:
        if getattr(config, to) and await place(session, to) is None:
            start = Place(cursor=head).model_dump(mode="json")
            await repository.put_value(session, _place_key(to), start)
    await repository.put_value(session, KEY, config.model_dump(mode="json"))


async def forget_receiver(session: AsyncSession) -> None:
    """Remove the address, the secret and the place of the webhook."""
    config = await load(session)
    await repository.put_value(session, KEY, Config(log=config.log).model_dump(mode="json"))
    row = await session.get(AppSetting, (DEFAULT_ORG, _place_key("webhook")))
    if row:
        await session.delete(row)
        await session.commit()


async def _store(session: AsyncSession, to: Destination, at: Place) -> None:
    # An UPDATE only: after a reset or a removal there is no row, and it must stay gone.
    await session.execute(
        update(AppSetting)
        .where(AppSetting.org_id == DEFAULT_ORG, AppSetting.key == _place_key(to))
        .values(value=at.model_dump(mode="json"))
    )
    await session.commit()


async def delivered_to(session: AsyncSession) -> int | None:
    """Every destination has the events up to this number. None: nothing is streamed."""
    if not plan.has_feature(STREAM):
        return None
    config = await load(session)
    places = [await place(session, to) for to in DESTINATIONS if getattr(config, to)]
    return min((p.cursor for p in places if p), default=None)


async def behind(session: AsyncSession, at: Place) -> tuple[int, datetime | None]:
    """How many events wait, and when the oldest of them happened."""
    query = select(func.count(), func.min(AuditEvent.created_at)).where(
        AuditEvent.org_id == DEFAULT_ORG, AuditEvent.id > at.cursor
    )
    count, oldest = (await session.execute(query)).one()
    return int(count), oldest


def _payload(event: Event, kind: Format = "kubeiq") -> dict[str, Any]:
    if kind == "otlp":
        return otlp.envelope([otlp.record(event)])
    return {"type": "kubeiq.audit", **event.model_dump(mode="json")}


def _body(event: Event, kind: Format) -> bytes:
    return encode(_payload(event, kind))


def encode(payload: dict[str, Any]) -> bytes:
    # ASCII only: control characters of any kind stay escaped, so one event is always one line.
    return json.dumps(payload, separators=(",", ":")).encode()


def example() -> bytes:
    """What Send Test delivers. It is not in the activity log and has no number."""
    now = datetime.now(UTC).isoformat()
    return encode({"type": "kubeiq.audit.test", "time": now, "detail": "Test from KubeiQ"})


def write_log(body: bytes) -> None:
    sys.stdout.write(body.decode() + "\n")
    sys.stdout.flush()


class Stream:
    def __init__(self, send: Send = webhook.send, log: Callable[[bytes], None] = write_log) -> None:
        self._send, self._log = send, log
        self._failures = dict.fromkeys(DESTINATIONS, 0)
        self._loops = {
            to: Loop(f"The audit stream ({to})", partial(self.step, to)) for to in DESTINATIONS
        }

    async def run(self) -> None:
        async with asyncio.TaskGroup() as group:  # ends when both have ended
            for loop in self._loops.values():
                group.create_task(loop.run())

    def wake(self) -> None:
        """Settings changed: use them now, also in the middle of a long wait."""
        for to, loop in self._loops.items():
            self._failures[to] = 0
            loop.wake()

    async def step(self, to: Destination) -> float:
        """Deliver everything that waits. Returns the seconds until the next look."""
        if not plan.has_feature(STREAM):
            return EVERY
        async with get_sessionmaker()() as session:
            config = await load(session)
            at = await place(session, to)
        if not getattr(config, to) or at is None:
            return EVERY
        head = await settled_id()
        while head is not None and at.cursor < head:
            async with get_sessionmaker()() as session:
                query = (
                    select(AuditEvent)
                    .where(
                        AuditEvent.org_id == DEFAULT_ORG,
                        AuditEvent.id > at.cursor,
                        AuditEvent.id <= head,
                    )
                    .order_by(AuditEvent.id)
                    .limit(BATCH)
                )
                rows = list(await session.scalars(query))
                bodies = await prepare(session, rows, partial(_body, kind=config.format))
            if not rows:
                break
            for row, body in zip(rows, bodies, strict=True):
                if self._loops[to].interrupted or not plan.has_feature(STREAM):
                    return 0
                if error := await self.deliver(to, config, body):
                    return await self._failed(to, at, error)
                self._failures[to] = 0
                at = Place(cursor=row.id, delivered_at=datetime.now(UTC))
                async with get_sessionmaker()() as session:
                    await _store(session, to, at)
        return EVERY

    async def _failed(self, to: Destination, at: Place, error: str) -> float:
        now = datetime.now(UTC)
        if at.error is None:
            logger.warning("The audit stream ({}) stopped: {}. Trying again", to, error)
        changed = {"error": error, "failing_since": at.failing_since or now}
        async with get_sessionmaker()() as session:
            await _store(session, to, at.model_copy(update=changed))
        wait = min(FIRST_RETRY * 2.0 ** min(self._failures[to], 10), LAST_RETRY)
        self._failures[to] += 1
        return wait

    async def deliver(self, to: Destination, config: Config, body: bytes) -> str | None:
        """Returns why it did not arrive, in plain words, or None."""
        try:
            if to == "log":
                await asyncio.to_thread(self._log, body)
            else:
                url, secret = decrypt(config.url or ""), decrypt(config.secret or "")
                await asyncio.to_thread(self._send, url, secret, body)
        except (SendError, SecretError) as exc:
            return str(exc)
        except Exception as exc:
            return f"Could not send ({type(exc).__name__})"
        return None
