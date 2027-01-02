"""Sleep schedules (ADR 0065): a namespace that is not production is scaled to zero outside its
working hours and brought back before them.

A person sets the schedule through the one gate for changes (ADR 0009). KubeiQ then acts on it by
itself, and before every action looks again: cluster changes are still on, and the cluster is not
labelled production. With cluster changes off it writes nothing at all.

What it scales down is written to the database first and to the cluster second, one workload at a
time. Whatever happens in between, KubeiQ knows what it may have touched and gives exactly that
back. The count on the workload (``kubeiq.io/sleep-replicas``) is a note for people with kubectl:
KubeiQ never reads it back, because anyone in the namespace can write it.
"""

import asyncio
import contextlib
import uuid
from datetime import UTC, datetime, time, timedelta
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
from kubeiq.clusters.kube import SLEEP_NOTE
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.core import k8s
from kubeiq.core.products import Holding
from kubeiq.core.times import UtcDatetime
from kubeiq.db.models import DEFAULT_ORG, CostSleep
from kubeiq.db.session import get_sessionmaker
from kubeiq.fixes import live
from kubeiq.fixes.live import RefusalError
from kubeiq.notifications import outbox
from kubeiq.notifications.models import Alert, RuleId
from kubeiq.products.cost import guard, lease, service
from kubeiq.products.cost.allocate import Priced
from kubeiq.products.cost.apply import KUBEIQ, _aware, _cluster, _path
from kubeiq.products.cost.prices import HOURS_PER_MONTH
from kubeiq.products.cost.waste import _system
from kubeiq.settings.service import changes_enabled

SET = "cost.sleep.schedule"
SLEEP = "cost.sleep"
WAKE = "cost.wake"
RULE: RuleId = "cost.sleep"  # the routine news: off until someone turns it on
STUCK: RuleId = "cost.stuck"  # KubeiQ could not give something back: on by default
LOOP_SECONDS = 60
COUNT_EVERY = timedelta(hours=1)  # how often a sleeping namespace's saving is counted
MOST_COUNTED = timedelta(hours=2)  # the most one look may count
RELEASE_HOLD = timedelta(minutes=30)  # awake for this long once KubeiQ gave a namespace back
RELEASE_TRIES = 5
MAX_SCHEDULES = 200
WEEK_MINUTES = 7 * 24 * 60
# Written on a workload KubeiQ scaled to zero, for people: the replicas it had.
HELD = SLEEP_NOTE
# Set by the workload's owner: "never" keeps it running through every schedule.
OPT_OUT = "kubeiq.io/sleep"
KINDS = {"Deployment": "deployments", "StatefulSet": "statefulsets"}
# These put the replicas back by themselves, so a sleep would only fight them.
_RECONCILED = ("Argo CD", "Flux")
_CLOCK = r"^([01]\d|2[0-3]):[0-5]\d$"

State = Literal["awake", "asleep"]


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
    uid: str | None = None  # the object it was read from: a new one of the same name is not it
    hourly: float = 0.0  # what its pods cost as it fell asleep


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


class Preview(BaseModel):
    """What a schedule would do, shown before it is saved (ADR 0009: a change is confirmed)."""

    asleep_now: bool  # the hours say asleep at this moment: it scales down within a minute
    next_change: UtcDatetime | None
    workloads: list[Held]
    skipped: list[Skipped]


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


def schedule(row: CostSleep, hourly: float, paused: str | None, now: datetime) -> Schedule:
    """``hourly``: what the workloads that would sleep cost as they run now. Asleep, it is what
    the workloads KubeiQ holds cost when they went to sleep."""
    rate = row.hourly if row.state != "awake" else hourly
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
        state="awake" if row.state == "awake" else "asleep",
        held=[Held.model_validate(h) for h in row.held],
        skipped=[Skipped.model_validate(s) for s in row.skipped],
        next_change=next_change(row, now) if row.enabled else None,
        awake_until=until if until and until > now else None,
        asleep_share=asleep_share(row),
        monthly=rate * HOURS_PER_MONTH * asleep_share(row),
        saved=row.saved,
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
    if guard.is_ours(body.namespace):
        raise HTTPException(
            status_code=422,
            detail=f"{body.namespace} is where KubeiQ or its agent runs. Asleep, it could not "
            "wake anything",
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


def _why_not(namespace: str, obj: dict[str, Any]) -> str | None:
    if guard.is_ours(namespace, obj):
        return "Part of KubeiQ, which has to stay up to wake the rest"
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


def restore_commands(row: CostSleep) -> list[str]:
    """What gives back by hand what KubeiQ holds, from its own record."""
    return [
        f"kubectl -n {row.namespace} scale {h['kind'].lower()}/{h['name']} "
        f"--replicas={h['replicas']}"
        for h in row.held
    ]


def costs(priced: Priced, namespace: str) -> dict[tuple[str, str], float]:
    """Per hour, the pods of each Deployment and StatefulSet in the namespace. Only compute:
    their volumes and load balancers keep costing while they sleep."""
    found: dict[tuple[str, str], float] = {}
    for pod in priced.pods:
        if pod.namespace == namespace and pod.workload.kind in KINDS and pod.node:
            key = (pod.workload.kind, pod.workload.name)
            found[key] = found.get(key, 0.0) + pod.cost
    return found


async def _listed(api: Any, namespace: str) -> list[tuple[str, dict[str, Any]]]:
    found = []
    for kind, plural in KINDS.items():
        listed = await asyncio.to_thread(
            k8s.get_json, api, f"/apis/apps/v1/namespaces/{namespace}/{plural}"
        )
        found += [(kind, item) for item in listed.get("items") or []]
    return found


async def preview(api: Any, body: ScheduleIn, priced: Priced, now: datetime) -> Preview:
    """What this schedule would scale down, read from the cluster now. Changes nothing."""
    row = CostSleep(
        days=body.days, wake_at=body.wake_at, sleep_at=body.sleep_at, timezone=body.timezone
    )
    paid = costs(priced, body.namespace)
    workloads, skipped = [], []
    for kind, item in await _listed(api, body.namespace):
        name = str(item["metadata"]["name"])
        if _replicas(item) == 0:
            continue
        reason = _why_not(body.namespace, item)
        if reason:
            skipped.append(Skipped(kind=kind, name=name, reason=reason))
        else:
            workloads.append(
                Held(
                    kind=kind,
                    name=name,
                    replicas=_replicas(item),
                    hourly=paid.get((kind, name), 0.0),
                )
            )
    return Preview(
        asleep_now=body.enabled and not awake(row, now),
        next_change=next_change(row, now) if body.enabled else None,
        workloads=workloads,
        skipped=skipped,
    )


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


async def _tell(
    session: AsyncSession, row: CostSleep, what: str, title: str, text: str, rule: RuleId = RULE
) -> None:
    """Leave a message for the notification channels. Said once per ``what``."""
    alert = Alert(
        key=f"{rule}:{row.id}:{what}",
        rule=rule,
        cluster_id=row.cluster_id,
        cluster=None,
        title=title,
        text=text,
        link="/cost#sleep",
    )
    await outbox.put(session, alert)


def _keep(row: CostSleep, held: dict[tuple[str, str], Held]) -> None:
    row.held = [h.model_dump() for h in held.values()]


async def put_to_sleep(
    session: AsyncSession, api: Any, row: CostSleep, priced: Priced | None, now: datetime
) -> None:
    """Scale every Deployment and StatefulSet of the namespace to zero.

    Each workload is written down before it is touched, and that is committed. If the cluster or
    KubeiQ fails halfway, the schedule stays "falling asleep" with a true list of what it may
    hold: the next round finishes the job, and waking gives back everything on the list.
    """
    if row.state == "awake":
        row.state, row.asleep_since, row.counted_at, row.skipped = "falling", now, now, []
        await session.commit()
        if await guard.being_fixed(session, row.cluster_id, row.namespace):
            row.state, row.asleep_since, row.counted_at = "awake", None, None
            await session.commit()
            return  # the next round, a minute later, asks again
    held = {(h["kind"], h["name"]): Held.model_validate(h) for h in row.held}
    paid = costs(priced, row.namespace) if priced else {}
    skipped: list[Skipped] = []
    for kind, item in await _listed(api, row.namespace):
        name, key = str(item["metadata"]["name"]), (kind, str(item["metadata"]["name"]))
        replicas = _replicas(item)
        if replicas == 0:
            continue  # asleep already, ours or not
        reason = _why_not(row.namespace, item)
        if reason is None:
            # Intent first: the record exists before the cluster changes.
            held[key] = Held(
                kind=kind,
                name=name,
                replicas=replicas,
                uid=item["metadata"].get("uid"),
                hourly=paid.get(key, 0.0),
            )
            _keep(row, held)
            await session.commit()
            try:
                path = _path(kind, row.namespace, name)
                await _cluster(live.send, api, path, _scale(item, 0, str(replicas)))
                continue
            except RefusalError as exc:
                reason = str(exc)
        if held.pop(key, None):  # it runs, so KubeiQ holds nothing of it
            _keep(row, held)
            await session.commit()
        skipped.append(Skipped(kind=kind, name=name, reason=reason[:300]))
    row.skipped = [s.model_dump() for s in skipped]
    row.state, row.last_error = "asleep", None
    row.hourly = sum(h.hourly for h in held.values())
    row.runs = (row.runs or 0) + 1
    found = list(held.values())
    detail = f"Put {len(found)} workloads to sleep" + (f": {_names(found)}" if found else "")
    if skipped:
        detail += f". Left {len(skipped)} running"
    await _note(session, row, SLEEP, detail, True)
    if row.runs == 1:
        await _tell(
            session,
            row,
            "first",
            f"{row.namespace} went to sleep for the first time",
            f"{detail}. It wakes as its schedule says: {hours(row)}.",
        )
    await session.commit()


async def wake(
    session: AsyncSession, api: Any, row: CostSleep, now: datetime, why: str, who: str = KUBEIQ
) -> bool:
    """Give every workload on the record its replicas back. One that somebody already started,
    deleted or made anew is left as it is. False: some could not be woken, and stay on the
    record for the next try."""
    left: list[Held] = []
    woken: list[Held] = []
    error: str | None = None
    counted = _countable(row, now)
    for held in [Held.model_validate(h) for h in row.held]:
        path = _path(held.kind, row.namespace, held.name)
        try:
            obj = await _cluster(live.get, api, path)
            if held.uid and obj["metadata"].get("uid") != held.uid:
                continue  # another object with the same name: not the one KubeiQ scaled
            if _replicas(obj) == 0:
                row.saved += held.hourly * counted  # seen at zero: this much was saved
                await _cluster(live.send, api, path, _scale(obj, held.replicas, None))
                woken.append(held)
            elif ops := _annotation(obj, None):
                await _cluster(live.send, api, path, ops)
        except RefusalError as exc:
            if "no longer exists" in str(exc):
                continue
            left.append(held)
            error = f"{held.name} could not be woken: {exc}"[:500]
        except Exception as exc:  # no answer: nobody knows, so it stays on the record
            left.append(held)
            error = f"{held.name} could not be woken: {describe_error(exc)}"[:500]
    row.counted_at = now if left else None
    if not left:
        row.asleep_since = None
    row.held = [h.model_dump() for h in left]
    row.hourly = sum(h.hourly for h in left)
    row.last_error = error
    if left:
        row.state = "asleep"
        await _tell(
            session,
            row,
            f"stuck:{now.date().isoformat()}",
            f"{row.namespace} could not be woken",
            f"{error}. Still at zero: {_names(left)}. To wake by hand: "
            + "; ".join(restore_commands(row)[:5]),
            STUCK,
        )
    else:
        row.state, row.skipped = "awake", []
    detail = f"Woke {len(woken)} workloads ({why})" + (f": {_names(woken)}" if woken else "")
    await _note(session, row, WAKE, detail if not error else f"{detail}. {error}", not left, who)
    await session.commit()
    return not left


def _countable(row: CostSleep, now: datetime) -> float:
    """The hours since the saving was last counted, at most ``MOST_COUNTED``: time KubeiQ did
    not look (it was down, cluster changes were off) is not claimed."""
    since = _aware(row.counted_at)
    if since is None or row.state == "awake":
        return 0.0
    return min(max((now - since).total_seconds(), 0.0), MOST_COUNTED.total_seconds()) / 3600


async def count(session: AsyncSession, api: Any, row: CostSleep, now: datetime) -> None:
    """Count what a sleeping namespace saved since the last look: only for workloads found
    still at zero, the same object KubeiQ scaled. One found running is credited nothing."""
    hours_seen = _countable(row, now)
    for held in [Held.model_validate(h) for h in row.held]:
        obj = None
        with contextlib.suppress(Exception):  # not seen, so not counted
            obj = await _cluster(live.get, api, _path(held.kind, row.namespace, held.name))
        same = obj is not None and (not held.uid or obj["metadata"].get("uid") == held.uid)
        if obj is not None and same and _replicas(obj) == 0:
            row.saved += held.hourly * hours_seen
    row.counted_at = now
    await session.commit()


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
    is; nobody when the clock did it. Raises ``lease.BusyError`` when another copy of KubeiQ, or
    another request, is on the same schedule."""
    async with lease.only(f"sleep:{row.id}"):
        await session.refresh(row)  # what the last actor left
        until = _aware(row.awake_until)
        if until and until <= now:
            row.awake_until = until = None
        want_asleep = row.enabled and until is None and not awake(row, now)
        # "falling": a sleep that was cut short. It is finished, or given back, like any other.
        done = row.state == "asleep" if want_asleep else row.state == "awake" and not row.held
        on = await changes_enabled(session)
        counted = _aware(row.counted_at)
        if done and on and row.held and counted and now - counted >= COUNT_EVERY:
            await count(session, registry.api_client(row.cluster_id), row, now)
            return
        if done or not on:
            # With the switch off KubeiQ writes nothing, waking included, and claims no saving.
            await session.commit()
            return
        api = registry.api_client(row.cluster_id)
        if not want_asleep:
            why = "kept awake by hand" if until else "as scheduled" if row.enabled else "off"
            await wake(session, api, row, now, why, by or KUBEIQ)
            return
        if await paused(session, registry, row.cluster_id) or guard.is_ours(row.namespace):
            await session.commit()
            return
        try:
            priced: Priced | None = (await service.see(session, registry, row.cluster_id)).priced
        except Exception:
            priced = None  # it still sleeps; its saving is counted as nothing
        await put_to_sleep(session, api, row, priced, now)
        service.forget_cluster(row.cluster_id)


async def holding(session: AsyncSession, cluster_ids: set[str] | None = None) -> list[Holding]:
    """What KubeiQ holds at zero now, with the commands that give it back by hand."""
    # As the database has it now, not as this session remembers it: a loop may have acted since.
    await session.execute(select(CostSleep).execution_options(populate_existing=True))
    return [
        Holding(
            product="cost",
            cluster_id=row.cluster_id,
            what=f"Namespace {row.namespace} is asleep: "
            + ", ".join(f"{h['name']} ({h['replicas']})" for h in row.held),
            restore=restore_commands(row),
        )
        for row in await rows(session)
        if row.held and (cluster_ids is None or row.cluster_id in cluster_ids)
    ]


async def release(
    session: AsyncSession, registry: ClusterRegistry, cluster_ids: set[str] | None, by: str
) -> list[Holding]:
    """Wake everything KubeiQ holds, before it loses the right or the way to do so (the switch
    goes off, a cluster is removed). Returns what it could not give back.

    Every schedule of these clusters is first held awake for ``RELEASE_HOLD``, and that is
    committed: the minute loop would otherwise put a namespace that is due back to sleep between
    this and the switch going off, and then nothing could wake it."""
    now = datetime.now(UTC)
    found = [
        (row.id, row.namespace)
        for row in await rows(session)
        if cluster_ids is None or row.cluster_id in cluster_ids
    ]
    for schedule_id, _ in found:
        row = await session.get(CostSleep, schedule_id, populate_existing=True)
        if row is not None and (_aware(row.awake_until) or now) < now + RELEASE_HOLD:
            row.awake_until = now + RELEASE_HOLD
    await session.commit()
    for schedule_id, namespace in found:
        try:
            # The loop may be in the middle of this one: it lets go within moments.
            for attempt in range(RELEASE_TRIES):
                try:
                    async with lease.only(f"sleep:{schedule_id}"):
                        row = await session.get(CostSleep, schedule_id, populate_existing=True)
                        if row is not None and (row.held or row.state != "awake"):
                            api = registry.api_client(row.cluster_id)
                            why = "before KubeiQ stops making changes"
                            await wake(session, api, row, now, why, by)
                    break
                except lease.BusyError:
                    if attempt == RELEASE_TRIES - 1:
                        raise
                    await asyncio.sleep(1)
        except Exception as exc:
            await session.rollback()
            logger.warning("Could not wake {}: {}", namespace, describe_error(exc))
    return await holding(session, cluster_ids)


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
            except lease.BusyError:
                continue  # another copy of KubeiQ is on it
            except Exception as exc:
                logger.debug("Sleep schedule {} failed: {}", schedule_id, describe_error(exc))
    return len(ids)


async def run_forever(registry: ClusterRegistry) -> None:
    while True:
        try:
            # One copy of KubeiQ runs the schedules; another takes over if it stops.
            if await lease.take("loop:sleep", 3 * LOOP_SECONDS):
                await run_once(registry)
        except Exception:
            logger.exception("Running sleep schedules failed")
        await asyncio.sleep(LOOP_SECONDS)
