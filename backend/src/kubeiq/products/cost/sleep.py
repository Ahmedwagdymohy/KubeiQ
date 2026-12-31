"""Sleep schedules (ADR 0065): a namespace that is not production is scaled to zero outside its
working hours and brought back before them.

A person sets the schedule through the one gate for changes (ADR 0009). KubeiQ then acts on it by
itself, and before every action looks again: cluster changes are still on, and the cluster is not
labelled production. What it scaled down is written on the workload too, so it can be undone with
kubectl when KubeiQ is gone.
"""

import asyncio
import uuid
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from loguru import logger
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository as audit
from kubeiq.auth.changes import production_name
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.core import k8s
from kubeiq.core.times import UtcDatetime
from kubeiq.db.models import DEFAULT_ORG, CostSleep
from kubeiq.db.session import get_sessionmaker
from kubeiq.fixes import live
from kubeiq.fixes.live import RefusalError
from kubeiq.products.cost import service, trend
from kubeiq.products.cost.apply import KUBEIQ, _aware, _cluster, _path
from kubeiq.products.cost.prices import HOURS_PER_MONTH
from kubeiq.products.cost.waste import _system
from kubeiq.settings.service import changes_enabled

SET = "cost.sleep.schedule"
SLEEP = "cost.sleep"
WAKE = "cost.wake"
LOOP_SECONDS = 60
MAX_SCHEDULES = 200
WEEK_MINUTES = 7 * 24 * 60
# Written on a workload KubeiQ scaled to zero: the replicas to give back.
HELD = "kubeiq.io/sleep-replicas"
# Set by the workload's owner: "never" keeps it running through every schedule.
OPT_OUT = "kubeiq.io/sleep"
KINDS = {"Deployment": "deployments", "StatefulSet": "statefulsets"}
# These put the replicas back by themselves, so a sleep would only fight them.
_RECONCILED = ("Argo CD", "Flux")
_CLOCK = r"^([01]\d|2[0-3]):[0-5]\d$"

# Where a pod finds the namespace it runs in.
_OWN = Path("/var/run/secrets/kubernetes.io/serviceaccount/namespace")

State = Literal["awake", "asleep"]


def own_namespaces() -> set[str]:
    """Namespaces KubeiQ may be running in itself: put to sleep, it could never wake anything."""
    names = {"kubeiq"}
    try:
        names.add(_OWN.read_text().strip())
    except OSError:
        pass  # not in a cluster
    return names


class ScheduleIn(BaseModel):
    """When the namespace is awake. Outside these hours it sleeps."""

    cluster_id: str = Field(min_length=1, max_length=512)
    namespace: str = Field(min_length=1, max_length=253)
    days: list[int] = Field(min_length=1, max_length=7)  # 0 is Monday
    wake_at: str = Field(pattern=_CLOCK)
    sleep_at: str = Field(pattern=_CLOCK)
    timezone: str = Field(min_length=1, max_length=64)
    enabled: bool = True

    @field_validator("days")
    @classmethod
    def _days(cls, value: list[int]) -> list[int]:
        if any(day < 0 or day > 6 for day in value):
            raise ValueError("Days are 0 (Monday) to 6 (Sunday)")
        return sorted(set(value))

    @field_validator("timezone")
    @classmethod
    def _timezone(cls, value: str) -> str:
        zone(value)
        return value

    @model_validator(mode="after")
    def _hours(self) -> "ScheduleIn":
        if self.wake_at == self.sleep_at:
            raise ValueError("The namespace has to wake and sleep at different times")
        return self


class WakeIn(BaseModel):
    hours: int = Field(default=2, ge=1, le=72)


class Held(BaseModel):
    kind: str
    name: str
    replicas: int


class Skipped(BaseModel):
    kind: str
    name: str
    reason: str


class Schedule(BaseModel):
    id: str
    cluster_id: str
    namespace: str
    days: list[int]
    wake_at: str
    sleep_at: str
    timezone: str
    enabled: bool
    state: State
    held: list[Held]
    skipped: list[Skipped]
    next_change: UtcDatetime | None  # when it sleeps or wakes next, as the schedule says
    awake_until: UtcDatetime | None  # woken by hand until then
    asleep_share: float  # of a week
    monthly: float  # an estimate of what sleeping frees a month
    saved: float  # so far
    currency: str
    paused: str | None  # why KubeiQ is not acting on it now
    username: str
    created_at: UtcDatetime


class Schedules(BaseModel):
    cluster_id: str
    production: bool  # schedules cannot be set here
    changes: bool  # cluster changes are on
    schedules: list[Schedule]


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError) as exc:  # not there, not a name, or a folder
        raise ValueError(f"'{name}' is not a time zone this server knows") from exc


def _clock(value: str) -> time:
    return time(int(value[:2]), int(value[3:]))


def awake(row: CostSleep, now: datetime) -> bool:
    """Whether the schedule has the namespace awake at this moment."""
    local = now.astimezone(zone(row.timezone))
    wake, sleep, at = _clock(row.wake_at), _clock(row.sleep_at), local.time()
    if wake < sleep:
        return local.weekday() in row.days and wake <= at < sleep
    # Awake over midnight: the hours after it belong to the day before.
    return (local.weekday() in row.days and at >= wake) or (
        (local.weekday() - 1) % 7 in row.days and at < sleep
    )


def next_change(row: CostSleep, now: datetime) -> datetime | None:
    """The next moment the schedule changes its mind. None: it never does (awake all week)."""
    tz = zone(row.timezone)
    local = now.astimezone(tz)
    state = awake(row, now)
    moments = sorted(
        datetime.combine(local.date() + timedelta(days=day), clock, tzinfo=tz).astimezone(UTC)
        for day in range(9)
        for clock in (_clock(row.wake_at), _clock(row.sleep_at))
    )
    return next((m for m in moments if m > now and awake(row, m) != state), None)


_DAY = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def hours(row: CostSleep) -> str:
    days = ", ".join(_DAY[d] for d in row.days)
    return f"{days} {row.wake_at} to {row.sleep_at} ({row.timezone})"


def asleep_share(row: CostSleep) -> float:
    wake, sleep = _clock(row.wake_at), _clock(row.sleep_at)
    minutes = (sleep.hour * 60 + sleep.minute - wake.hour * 60 - wake.minute) % (24 * 60)
    return 1 - len(row.days) * minutes / WEEK_MINUTES


def _saved(row: CostSleep, now: datetime) -> float:
    since = _aware(row.asleep_since)
    running = (now - since).total_seconds() / 3600 if row.state == "asleep" and since else 0.0
    return row.saved + row.hourly * max(running, 0.0)


def schedule(row: CostSleep, hourly: float, paused: str | None, now: datetime) -> Schedule:
    """``hourly``: what the namespace costs as it runs now. Asleep, that is what it cost when it
    went to sleep."""
    rate = row.hourly if row.state == "asleep" else hourly
    until = _aware(row.awake_until)
    return Schedule(
        id=row.id,
        cluster_id=row.cluster_id,
        namespace=row.namespace,
        days=list(row.days),
        wake_at=row.wake_at,
        sleep_at=row.sleep_at,
        timezone=row.timezone,
        enabled=row.enabled,
        state="asleep" if row.state == "asleep" else "awake",
        held=[Held.model_validate(h) for h in row.held],
        skipped=[Skipped.model_validate(s) for s in row.skipped],
        next_change=next_change(row, now) if row.enabled else None,
        awake_until=until if until and until > now else None,
        asleep_share=asleep_share(row),
        monthly=rate * HOURS_PER_MONTH * asleep_share(row),
        saved=_saved(row, now),
        currency=row.currency,
        paused=paused or row.last_error,
        username=row.username,
        created_at=row.created_at,
    )


async def rows(session: AsyncSession, cluster_id: str | None = None) -> list[CostSleep]:
    query = select(CostSleep).where(CostSleep.org_id == DEFAULT_ORG)
    if cluster_id is not None:
        query = query.where(CostSleep.cluster_id == cluster_id)
    return list((await session.scalars(query.order_by(CostSleep.namespace))).all())


async def row_of(session: AsyncSession, schedule_id: str) -> CostSleep:
    row = await session.get(CostSleep, schedule_id)
    if row is None or row.org_id != DEFAULT_ORG:
        raise HTTPException(status_code=404, detail="No such schedule")
    return row


def allowed(body: ScheduleIn, production: bool) -> None:
    """What no schedule may do, whoever asks."""
    if production:
        raise HTTPException(
            status_code=422,
            detail="Sleep schedules are for clusters that are not production. This one is "
            "labelled production",
        )
    if body.namespace in own_namespaces():
        raise HTTPException(
            status_code=422,
            detail=f"{body.namespace} is where KubeiQ runs. Asleep, it could not wake anything",
        )
    if _system(body.namespace):
        raise HTTPException(
            status_code=422, detail=f"{body.namespace} runs the cluster itself and cannot sleep"
        )


async def create(session: AsyncSession, body: ScheduleIn, currency: str, by: str) -> CostSleep:
    found = await rows(session)
    if len(found) >= MAX_SCHEDULES:
        raise HTTPException(status_code=422, detail=f"At most {MAX_SCHEDULES} sleep schedules")
    if any(r.cluster_id == body.cluster_id and r.namespace == body.namespace for r in found):
        raise HTTPException(
            status_code=409, detail=f"{body.namespace} already has a sleep schedule"
        )
    row = CostSleep(
        id=uuid.uuid4().hex[:16],
        cluster_id=body.cluster_id,
        namespace=body.namespace,
        days=body.days,
        wake_at=body.wake_at,
        sleep_at=body.sleep_at,
        timezone=body.timezone,
        enabled=body.enabled,
        currency=currency,
        username=by,
    )
    session.add(row)
    await session.commit()
    return row


def _replicas(obj: dict[str, Any]) -> int:
    value = (obj.get("spec") or {}).get("replicas")
    return 1 if value is None else int(value)


def _annotation(obj: dict[str, Any], value: str | None) -> list[dict[str, Any]]:
    """JSON patch steps that set or remove KubeiQ's note on the object."""
    notes = (obj.get("metadata") or {}).get("annotations")
    at = "/metadata/annotations/" + HELD.replace("~", "~0").replace("/", "~1")
    if value is None:
        return [{"op": "remove", "path": at}] if notes and HELD in notes else []
    if notes is None:
        return [{"op": "add", "path": "/metadata/annotations", "value": {HELD: value}}]
    return [{"op": "add", "path": at, "value": value}]


def _scale(obj: dict[str, Any], to: int, note: str | None) -> list[dict[str, Any]]:
    """Bound to the object as it was read: a workload somebody scaled meanwhile is refused."""
    meta = obj["metadata"]
    steps: list[dict[str, Any]] = [
        {"op": "test", "path": "/metadata/uid", "value": meta.get("uid")},
        {"op": "test", "path": "/metadata/resourceVersion", "value": meta.get("resourceVersion")},
    ]
    op = "replace" if (obj.get("spec") or {}).get("replicas") is not None else "add"
    return [*steps, {"op": op, "path": "/spec/replicas", "value": to}, *_annotation(obj, note)]


def _why_not(obj: dict[str, Any]) -> str | None:
    notes = (obj.get("metadata") or {}).get("annotations") or {}
    if notes.get(OPT_OUT) == "never":
        return "Marked to never sleep"
    for owner in live.managed_by(obj):
        if owner.tool in _RECONCILED:
            return f"{owner.tool} manages it and would start it again"
    return None


def _names(found: list[Held]) -> str:
    shown = ", ".join(h.name for h in found[:8])
    return shown + (f" and {len(found) - 8} more" if len(found) > 8 else "")


async def _note(
    session: AsyncSession, row: CostSleep, action: str, detail: str, ok: bool, who: str = KUBEIQ
) -> None:
    await audit.record(
        session,
        who,
        action,
        target=f"namespace/{row.namespace}",
        cluster_id=row.cluster_id,
        namespace=row.namespace,
        detail=f"{detail}. Schedule set by {row.username}",
        ok=ok,
    )


async def put_to_sleep(
    session: AsyncSession, api: Any, row: CostSleep, hourly: float, now: datetime
) -> None:
    """Scale every Deployment and StatefulSet of the namespace to zero, and remember each."""
    held = [Held.model_validate(h) for h in row.held]
    skipped: list[Skipped] = []
    for kind, plural in KINDS.items():
        listed = await asyncio.to_thread(
            k8s.get_json, api, f"/apis/apps/v1/namespaces/{row.namespace}/{plural}"
        )
        for item in listed.get("items") or []:
            name = item["metadata"]["name"]
            replicas = _replicas(item)
            if replicas == 0:
                continue
            reason = _why_not(item)
            if reason is None:
                try:
                    path = _path(kind, row.namespace, name)
                    await _cluster(live.send, api, path, _scale(item, 0, str(replicas)))
                    held.append(Held(kind=kind, name=name, replicas=replicas))
                    continue
                except RefusalError as exc:
                    reason = str(exc)
            skipped.append(Skipped(kind=kind, name=name, reason=reason[:300]))
    row.held = [h.model_dump() for h in held]
    row.skipped = [s.model_dump() for s in skipped]
    row.state, row.asleep_since, row.hourly, row.last_error = "asleep", now, hourly, None
    detail = f"Put {len(held)} workloads to sleep" + (f": {_names(held)}" if held else "")
    if skipped:
        detail += f". Left {len(skipped)} running"
    await _note(session, row, SLEEP, detail, True)
    await session.commit()


async def wake(
    session: AsyncSession, api: Any, row: CostSleep, now: datetime, why: str, who: str = KUBEIQ
) -> bool:
    """Give every workload its replicas back. One that somebody already started, or deleted, is
    left as it is. False: some could not be woken, and stay on the list for the next try."""
    left: list[Held] = []
    woken: list[Held] = []
    error: str | None = None
    for held in [Held.model_validate(h) for h in row.held]:
        path = _path(held.kind, row.namespace, held.name)
        try:
            obj = await _cluster(live.get, api, path)
            if _replicas(obj) == 0:
                await _cluster(live.send, api, path, _scale(obj, held.replicas, None))
                woken.append(held)
            elif ops := _annotation(obj, None):
                await _cluster(live.send, api, path, ops)
        except RefusalError as exc:
            if "no longer exists" in str(exc):
                continue
            left.append(held)
            error = f"{held.name} could not be woken: {exc}"[:500]
    since = _aware(row.asleep_since)
    if since and row.state == "asleep":
        row.saved += row.hourly * max((now - since).total_seconds(), 0.0) / 3600
        row.asleep_since = now if left else None
    row.held = [h.model_dump() for h in left]
    row.last_error = error
    if not left:
        row.state, row.skipped = "awake", []
    detail = f"Woke {len(woken)} workloads ({why})" + (f": {_names(woken)}" if woken else "")
    await _note(session, row, WAKE, detail if not error else f"{detail}. {error}", not left, who)
    await session.commit()
    return not left


async def paused(session: AsyncSession, registry: ClusterRegistry, cluster_id: str) -> str | None:
    """Why KubeiQ may not put anything to sleep here right now."""
    if not await changes_enabled(session):
        return "Cluster changes are turned off, so this schedule is paused"
    try:
        if await production_name(session, registry, cluster_id):
            return "The cluster is labelled production now, so nothing is put to sleep"
    except HTTPException:
        return "The cluster is no longer connected"
    return None


async def act(
    session: AsyncSession,
    registry: ClusterRegistry,
    row: CostSleep,
    now: datetime,
    by: str | None = None,
) -> None:
    """Bring one namespace in line with its schedule. ``by``: the person whose request this
    is; nobody when the clock did it."""
    until = _aware(row.awake_until)
    if until and until <= now:
        row.awake_until = until = None
    want_asleep = row.enabled and until is None and not awake(row, now)
    if want_asleep == (row.state == "asleep"):
        await session.commit()
        return
    if not await changes_enabled(session):
        return  # the switch covers waking too: an admin turned every change off
    api = registry.api_client(row.cluster_id)
    if not want_asleep:
        why = "kept awake by hand" if until else "as scheduled" if row.enabled else "schedule off"
        await wake(session, api, row, now, why, by or KUBEIQ)
        return
    if await paused(session, registry, row.cluster_id) or row.namespace in own_namespaces():
        return
    seen = await service.see(session, registry, row.cluster_id)
    hourly = trend.spent(seen.priced).get(row.namespace, 0.0)
    await put_to_sleep(session, api, row, hourly, now)


async def run_once(registry: ClusterRegistry, now: datetime | None = None) -> int:
    now = now or datetime.now(UTC)
    async with get_sessionmaker()() as session:
        ids = [r.id for r in await rows(session)]
    for schedule_id in ids:
        # Its own session: one cluster that does not answer leaves the others alone.
        async with get_sessionmaker()() as session:
            row = await session.get(CostSleep, schedule_id)
            if row is None:
                continue
            try:
                await act(session, registry, row, now)
            except Exception as exc:
                logger.debug("Sleep schedule {} failed: {}", schedule_id, describe_error(exc))
    return len(ids)


async def run_forever(registry: ClusterRegistry) -> None:
    while True:
        try:
            await run_once(registry)
        except Exception:
            logger.exception("Running sleep schedules failed")
        await asyncio.sleep(LOOP_SECONDS)
