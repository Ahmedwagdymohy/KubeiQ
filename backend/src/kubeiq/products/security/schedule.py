"""Scans on a schedule: once a day, once a week or every few hours, for each cluster an admin turned
it on for (ADR 0035).

The database holds when each cluster is due, so nothing is lost in a restart. Every KubeiQ process
looks; the one that moves ``next_run_at`` on starts the scan. The next time is counted from now, so
however many were missed while KubeiQ was off, one scan makes up for them.
"""

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from loguru import logger
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import membership
from kubeiq.auth import repository as auth_repository
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.core.times import UtcDatetime
from kubeiq.db.models import DEFAULT_ORG, SecurityScan, SecuritySchedule
from kubeiq.db.session import get_sessionmaker
from kubeiq.products.security import service

TICK_SECONDS = 30
STARTED_BY = "schedule"
# Scans are heavy on KubeiQ and on the registries: no more than this many scheduled ones together,
# and one more at most every tick.
MAX_RUNNING = 2
# Clusters set to the same hour start within this time after it, each always at the same minute.
SPREAD = timedelta(minutes=30)
RETRY = timedelta(hours=1)  # when the cluster did not answer

Mode = Literal["off", "hours", "daily", "weekly"]
# Browsers still say these older names, which a server's time zone data may not have.
_RENAMED = {
    "Africa/Asmera": "Africa/Asmara",
    "America/Buenos_Aires": "America/Argentina/Buenos_Aires",
    "America/Godthab": "America/Nuuk",
    "America/Indianapolis": "America/Indiana/Indianapolis",
    "Asia/Calcutta": "Asia/Kolkata",
    "Asia/Katmandu": "Asia/Kathmandu",
    "Asia/Rangoon": "Asia/Yangon",
    "Asia/Saigon": "Asia/Ho_Chi_Minh",
    "Atlantic/Faeroe": "Atlantic/Faroe",
    "Europe/Kiev": "Europe/Kyiv",
    "Etc/UTC": "UTC",
}
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError) as exc:  # not there, not a name, or a folder
        raise ValueError(f"'{name}' is not a time zone this server knows") from exc


class Plan(BaseModel):
    mode: Mode
    every: int = Field(default=24, ge=1, le=168)  # hours
    hour: int = Field(default=2, ge=0, le=23)
    weekday: int = Field(default=0, ge=0, le=6)  # 0 is Monday
    timezone: str = Field(default="UTC", max_length=64, pattern=r"^[A-Za-z0-9_+/-]+$")

    def said(self) -> str:
        """For the activity log."""
        if self.mode == "off":
            return "Off"
        if self.mode == "hours":
            return "Every hour" if self.every == 1 else f"Every {self.every} hours"
        at = f"at {self.hour:02}:00 {self.timezone}"
        return f"Daily {at}" if self.mode == "daily" else f"{_DAYS[self.weekday]}s {at}"


class ScheduleIn(Plan):
    @field_validator("timezone")
    @classmethod
    def _known(cls, value: str) -> str:
        value = _RENAMED.get(value, value)
        _zone(value)
        return value


class ScheduleOut(Plan):
    next_run_at: UtcDatetime | None = None
    # Why there was no scan the last time it was due, and when that was.
    note: str | None = None
    note_at: UtcDatetime | None = None


def offset(cluster_id: str) -> timedelta:
    """This cluster's place in the half hour, the same in every process and after a restart."""
    digest = hashlib.sha256(cluster_id.encode()).digest()
    return timedelta(seconds=int.from_bytes(digest[:4]) % int(SPREAD.total_seconds()))


def next_run(
    plan: Plan, cluster_id: str, now: datetime, due: datetime | None = None
) -> datetime | None:
    """The first time after ``now``. ``due``: the time that is being served, for the rhythm of
    "every few hours"."""
    if plan.mode == "off":
        return None
    place = offset(cluster_id)
    if plan.mode == "hours":
        step = timedelta(hours=plan.every)
        if due is None:
            return now + place
        return due + step * max(1, (now - due) // step + 1)
    zone = _zone(plan.timezone)
    today = now.astimezone(zone).date()
    for ahead in range(9):
        day = today + timedelta(days=ahead)
        if plan.mode == "weekly" and day.weekday() != plan.weekday:
            continue
        # An hour the clocks skip becomes the one after it; one they repeat counts the first time.
        at = datetime(day.year, day.month, day.day, plan.hour, tzinfo=zone).astimezone(UTC) + place
        if at > now:
            return at
    raise AssertionError("a week has every day")  # pragma: no cover


def _plan(row: SecuritySchedule) -> Plan:
    return Plan.model_validate(
        {
            "mode": row.mode,
            "every": row.every,
            "hour": row.hour,
            "weekday": row.weekday,
            "timezone": row.timezone,
        }
    )


async def _row(session: AsyncSession, cluster_id: str) -> SecuritySchedule | None:
    return await session.get(SecuritySchedule, (DEFAULT_ORG, cluster_id), populate_existing=True)


async def load(session: AsyncSession, cluster_id: str) -> ScheduleOut:
    row = await _row(session, cluster_id)
    if row is None:
        return ScheduleOut(mode="off")
    return ScheduleOut(
        **_plan(row).model_dump(), next_run_at=row.next_run_at, note=row.note, note_at=row.note_at
    )


async def save(
    session: AsyncSession, cluster_id: str, plan: ScheduleIn, username: str
) -> ScheduleOut:
    now = datetime.now(UTC)
    row = await _row(session, cluster_id)
    if row is None:
        row = SecuritySchedule(cluster_id=cluster_id)
        session.add(row)
    elif row.next_run_at is not None and _plan(row).model_dump() == plan.model_dump():
        return await load(session, cluster_id)  # saved again unchanged: it keeps its rhythm
    row.mode, row.every, row.hour, row.weekday = plan.mode, plan.every, plan.hour, plan.weekday
    row.timezone, row.updated_by, row.updated_at = plan.timezone, username, now
    row.next_run_at = next_run(plan, cluster_id, now)
    row.note = row.note_at = None
    await session.commit()
    return await load(session, cluster_id)


async def _claim(
    session: AsyncSession, cluster_id: str, due: datetime, following: datetime | None
) -> bool:
    """Take this run. Only one process finds the time it read still there."""
    done = await session.execute(
        update(SecuritySchedule)
        .where(
            SecuritySchedule.org_id == DEFAULT_ORG,
            SecuritySchedule.cluster_id == cluster_id,
            SecuritySchedule.next_run_at == due,
        )
        .values(next_run_at=following, note=None, note_at=None)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return bool(getattr(done, "rowcount", 0))


async def _note(
    session: AsyncSession, cluster_id: str, note: str, now: datetime, sooner: datetime | None = None
) -> None:
    values: dict[str, object] = {"note": note[:500], "note_at": now}
    await session.execute(
        update(SecuritySchedule)
        .where(SecuritySchedule.org_id == DEFAULT_ORG, SecuritySchedule.cluster_id == cluster_id)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if sooner is not None:
        await session.execute(
            update(SecuritySchedule)
            .where(
                SecuritySchedule.org_id == DEFAULT_ORG,
                SecuritySchedule.cluster_id == cluster_id,
                SecuritySchedule.next_run_at > sooner,
            )
            .values(next_run_at=sooner)
            .execution_options(synchronize_session=False)
        )
    await session.commit()


async def _unreadable(registry: ClusterRegistry, cluster_id: str) -> str | None:
    status = await registry.check(cluster_id)
    if not status.reachable:
        return status.error or "The cluster is unreachable"
    if status.can_read is False:
        return status.error or "KubeiQ may not read this cluster"
    return None


async def tick(registry: ClusterRegistry, now: datetime | None = None) -> str | None:
    """Start the scan that is due the longest, if there is room. Returns its cluster."""
    now = now or datetime.now(UTC)
    async with get_sessionmaker()() as session:
        await service.sweep(session, now)
        rows = await session.scalars(
            select(SecuritySchedule)
            .where(
                SecuritySchedule.org_id == DEFAULT_ORG,
                SecuritySchedule.mode != "off",
                SecuritySchedule.next_run_at <= now,
            )
            .order_by(SecuritySchedule.next_run_at)
        )
        due = [(r.cluster_id, _plan(r), r.next_run_at) for r in rows.all() if r.next_run_at]
        if not due:
            return None
        running = await session.scalar(
            select(func.count())
            .select_from(SecurityScan)
            .where(SecurityScan.status == "running", SecurityScan.trigger == "schedule")
        )
        if int(running or 0) >= MAX_RUNNING:
            return None
        # The clusters KubeiQ works with (ADR 0012), like Watch.
        wanted = await auth_repository.project_clusters(session)
        wanted -= await membership.hidden(session)
        wanted &= {c.id for c in registry.list_clusters()}
        for cluster_id, plan, at in due:
            if cluster_id not in wanted:
                continue
            try:
                following, problem = next_run(plan, cluster_id, now, at), None
            except ValueError as exc:  # an update of the server's time zones dropped this one
                following, problem = now + timedelta(days=1), str(exc)
            if not await _claim(session, cluster_id, at, following):
                continue
            if problem is None and (problem := await _unreadable(registry, cluster_id)):
                await _note(session, cluster_id, problem, now, sooner=now + RETRY)
                continue
            if problem is not None:
                await _note(session, cluster_id, problem, now)
                continue
            try:
                await service.start(session, registry, cluster_id, STARTED_BY, "schedule")
            except service.ScanBusyError:
                note = "Someone's scan was running at that time, and it counts as this one"
                await _note(session, cluster_id, note, now)
                continue
            return cluster_id
    return None


async def run_forever(registry: ClusterRegistry) -> None:
    from kubeiq.products.security import digest  # it uses this module's times

    while True:
        await asyncio.sleep(TICK_SECONDS)
        try:
            await tick(registry)
        except Exception:
            logger.exception("Could not look for scheduled security scans")
        try:
            await digest.tick(registry)
        except Exception:
            logger.exception("Could not write the weekly security digest")
