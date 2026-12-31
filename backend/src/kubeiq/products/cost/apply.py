"""Applying a right-sizing recommendation, watching it, and taking it back (ADR 0063).

A change to a cluster, so it passes the one gate every change passes (ADR 0009): changes are on,
the person may fix here, production names are typed, every attempt is recorded. The browser names
a workload and nothing else. The server works the recommendation out again, plans it on the live
object, has the API server try it (dry run) and keeps the exact edits. Applying names that review.

After a change KubeiQ watches the workload. If its new pods are killed for memory, keep
restarting or cannot be scheduled, the old values go back by themselves. Each change is a line in
the savings ledger.
"""

import asyncio
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast

from fastapi import HTTPException
from kubernetes.client.exceptions import ApiException
from loguru import logger
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository as audit
from kubeiq.auth.changes import allow_change, production_name
from kubeiq.auth.deps import Principal
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.kube import resource_path
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.core import k8s
from kubeiq.core.times import UtcDatetime
from kubeiq.db.models import DEFAULT_ORG, CostChange
from kubeiq.db.session import get_sessionmaker
from kubeiq.fixes import live, plan
from kubeiq.fixes.live import Owner, RefusalError
from kubeiq.fixes.plan import Edit
from kubeiq.products.cost.prices import HOURS_PER_MONTH
from kubeiq.products.cost.rightsize import Amount, Recommendation
from kubeiq.usage.quantity import parse

APPLY = "cost.rightsize"
REVERT = "cost.rightsize.revert"
KUBEIQ = "KubeiQ"  # who took a change back when nobody did
REVIEW_FOR = timedelta(minutes=10)
WATCH_SECONDS = 60
UNSCHEDULED_FOR = timedelta(minutes=5)
RESTARTS = 3  # of one container of a new pod: it does not stay up
KEEP = timedelta(days=400)
BACK_TRIES = 5
BACK_PAUSE = 0.5  # seconds


class BusyError(Exception):
    """The workload was written by something else every time KubeiQ tried. Nothing changed, and
    the next try may get through."""


Status = Literal[
    "review",  # planned and tried, nothing changed yet
    "applied",  # in the cluster, and watched
    "kept",  # the watch ended with nothing wrong
    "reverted",  # KubeiQ took it back after a regression
    "undone",  # a person took it back
    "changed",  # someone else changed the same fields since: no longer KubeiQ's to judge
    "gone",  # the workload was deleted
    "failed",  # taking it back did not work: a person has to look
]
IN_EFFECT = ("applied", "kept")


class ReviewIn(BaseModel):
    cluster_id: str = Field(min_length=1, max_length=512)
    namespace: str = Field(min_length=1, max_length=253)
    kind: Literal["Deployment", "StatefulSet", "DaemonSet"]
    name: str = Field(min_length=1, max_length=253)


class ApplyIn(BaseModel):
    confirm: str | None = Field(default=None, max_length=128)
    # How long KubeiQ watches the workload and takes the change back if it gets worse.
    watch_minutes: int = Field(default=60, ge=10, le=1440)


class ConfirmIn(BaseModel):
    confirm: str | None = Field(default=None, max_length=128)


class Line(BaseModel):
    """One field of the change, in words."""

    container: str
    field: str  # "CPU request"
    before: str | None
    after: str | None


class Review(BaseModel):
    id: str
    summary: str
    namespace: str
    kind: str
    name: str
    lines: list[Line]
    before: str  # the live object as YAML
    after: str  # what the API server would store (a server-side dry run)
    owners: list[Owner]
    warnings: list[str]
    confirm_name: str | None  # production: the name to type
    monthly: float
    currency: str
    expires_at: UtcDatetime


class Entry(BaseModel):
    """A line of the savings ledger."""

    id: str
    namespace: str
    kind: str
    name: str
    summary: str
    lines: list[Line]
    status: Status
    monthly: float  # the estimate when it was applied; negative: it costs more
    saved: float  # so far, for the time it was in effect
    currency: str
    username: str
    applied_at: UtcDatetime | None
    watch_until: UtcDatetime | None
    ended_at: UtcDatetime | None
    ended_by: str | None
    reason: str | None
    can_undo: bool


class Ledger(BaseModel):
    cluster_id: str
    currency: str
    in_effect_monthly: float  # what the changes still in the cluster save a month
    saved: float  # so far, by every change for as long as it was in effect
    entries: list[Entry]
    confirm_name: str | None = None  # production: the name to type before taking one back


def cpu(cores: float) -> str:
    return f"{round(cores * 1000)}m"


def memory(amount: float) -> str:
    return f"{round(amount / 2**20)}Mi"


def _same(live_value: Any, seen: float | None) -> bool:
    """Whether the live field still holds what the recommendation saw."""
    if live_value is None or seen is None:
        return live_value is None and seen is None
    return abs(parse(live_value) - seen) <= max(1e-9, 1e-6 * seen)


def edits_for(obj: dict[str, Any], recs: list[Recommendation]) -> list[Edit]:
    """The fields to write. Raises ``PlanError`` (stale) when the workload is no longer what the
    recommendation was worked out from."""
    edits: list[Edit] = []
    for rec in recs:
        base = ["spec", "template", "spec", "containers", f"name={rec.container}", "resources"]
        if plan.read(obj, base[:-1]) is None:
            raise plan.PlanError(f"Container {rec.container} is no longer there", stale=True)
        parts: list[tuple[str, Amount, Any]] = [
            ("cpu", rec.cpu, cpu),
            ("memory", rec.memory, memory),
        ]
        for resource, amount, say in parts:
            for section, seen, new in (
                ("requests", amount.request, amount.recommended),
                ("limits", amount.limit, amount.recommended_limit),
            ):
                if new is None:
                    continue
                at = [*base, section, resource]
                now = plan.read(obj, at)
                if not _same(now, seen):
                    raise plan.PlanError(
                        "The workload changed since this was recommended. Load the page again",
                        stale=True,
                    )
                edits.append(Edit(at=at, before=now, after=say(new)))
    if not edits:
        raise plan.PlanError("There is nothing to change on this workload")
    return edits


def lines_of(edits: list[Edit]) -> list[Line]:
    found = []
    for e in edits:
        container = next(s for s in e.at if s.startswith("name=")).removeprefix("name=")
        resource = "CPU" if e.at[-1] == "cpu" else "Memory"
        field = f"{resource} {'request' if e.at[-2] == 'requests' else 'limit'}"
        found.append(Line(container=container, field=field, before=e.before, after=e.after))
    return found


def _summary(name: str, lines: list[Line]) -> str:
    said = [f"{x.container} {x.field.lower()} {x.before or 'not set'} to {x.after}" for x in lines]
    return f"Right-size {name}: {'; '.join(said)}"[:500]


def _path(kind: str, namespace: str, name: str) -> str:
    group, version, resource = plan.PATHS[kind]
    return resource_path(group, version, resource, namespace, name)


def _target(row: CostChange) -> str:
    return f"{plan.PATHS[row.kind][2]}/{row.name}"


def _edits(row: CostChange) -> list[Edit]:
    return [Edit.model_validate(e) for e in row.edits]


def _aware(value: datetime | None) -> datetime | None:
    return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


def entry(row: CostChange, now: datetime | None = None) -> Entry:
    now = now or datetime.now(UTC)
    applied, ended = _aware(row.applied_at), _aware(row.ended_at)
    hours = ((ended or now) - applied).total_seconds() / 3600 if applied else 0.0
    return Entry(
        id=row.id,
        namespace=row.namespace,
        kind=row.kind,
        name=row.name,
        summary=row.summary,
        lines=lines_of(_edits(row)),
        status=cast(Status, row.status),
        monthly=row.monthly,
        saved=row.monthly * max(hours, 0.0) / HOURS_PER_MONTH,
        currency=row.currency,
        username=row.username,
        applied_at=applied,
        watch_until=_aware(row.watch_until),
        ended_at=ended,
        ended_by=row.ended_by,
        reason=row.reason,
        can_undo=row.status in IN_EFFECT,
    )


async def _cluster(fn: Callable[..., dict[str, Any]], *args: Any, **kw: Any) -> dict[str, Any]:
    """Call the cluster. A clear "no" becomes a RefusalError; after a timeout or a 5xx nobody
    knows whether a change went through, so that is left as it is."""
    try:
        return await asyncio.to_thread(fn, *args, **kw)
    except ApiException as exc:
        if exc.status and 400 <= exc.status < 500 and exc.status not in (408, 429):
            raise live.refusal(exc) from None
        raise


def _healthy(obj: dict[str, Any]) -> bool:
    spec, status = obj.get("spec") or {}, obj.get("status") or {}
    wanted = spec.get("replicas", status.get("desiredNumberScheduled", 1)) or 0
    ready = status.get("readyReplicas", status.get("numberReady", 0)) or 0
    return wanted > 0 and ready >= wanted


async def review(
    session: AsyncSession,
    registry: ClusterRegistry,
    user: Principal,
    body: ReviewIn,
    recs: list[Recommendation],
    currency: str,
) -> Review:
    """Plan the change on the live object and have the API server try it. Changes nothing.
    ``recs``: what the server recommends for this workload now."""
    target = f"{plan.PATHS[body.kind][2]}/{body.name}"
    await allow_change(
        session,
        registry,
        user,
        body.cluster_id,
        body.namespace,
        None,
        APPLY,
        target,
        permission="fix",
        ask_name=False,
    )
    recs = [r for r in recs if r.applicable]
    if not recs:
        raise HTTPException(status_code=409, detail="There is no recommendation for it any more")
    try:
        api = registry.api_client(body.cluster_id)
        path = _path(body.kind, body.namespace, body.name)
        now = await _cluster(live.get, api, path)
        edits = edits_for(now, recs)
        ops, _ = plan.patch(now, edits)
        result = await _cluster(live.send, api, path, ops, dry_run=True)
    except plan.PlanError as exc:
        raise HTTPException(status_code=409 if exc.stale else 422, detail=str(exc)) from None
    except RefusalError as exc:
        await audit.record(
            session,
            user.username,
            APPLY,
            target=target,
            cluster_id=body.cluster_id,
            namespace=body.namespace,
            detail=f"Refused in review: {exc}",
            ok=False,
        )
        raise HTTPException(status_code=exc.status, detail=exc.shown) from None
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=describe_error(exc)) from None
    if not plan.holds(result, edits, "after"):
        raise HTTPException(
            status_code=422,
            detail="The cluster would not keep this change: a policy in it sets these fields",
        )
    # The API server may write the same amount another way (1000m as 1): keep its spelling.
    edits = [e.model_copy(update={"after": plan.read(result, e.at)}) for e in edits]
    lines = lines_of(edits)
    warnings = ["Its pods are replaced with new ones, as the workload's own rollout rules say"]
    if (now.get("spec") or {}).get("paused"):
        warnings = ["This Deployment is paused: its pods are not replaced until it is resumed"]
    healthy = _healthy(now)
    if not healthy:
        warnings.append(
            "Not all of its pods are ready now, so KubeiQ cannot tell new restarts from old "
            "ones. It takes the change back only after an out-of-memory kill"
        )
    seen = set()
    for rec in recs:
        for note in rec.notes:
            if note.kind not in seen and note.kind not in ("oom", "at_limit", "no_request"):
                seen.add(note.kind)
                warnings.append(note.text)
    await session.execute(
        delete(CostChange).where(
            CostChange.status == "review", CostChange.created_at < datetime.now(UTC) - REVIEW_FOR
        )
    )
    row = CostChange(
        id=uuid.uuid4().hex[:16],
        cluster_id=body.cluster_id,
        namespace=body.namespace,
        kind=body.kind,
        name=body.name,
        summary=_summary(body.name, lines),
        edits=[e.model_dump(mode="json") for e in edits],
        ops=ops,
        status="review",
        monthly=sum(r.monthly for r in recs),
        currency=currency,
        healthy_before=healthy,
        username=user.username,
    )
    session.add(row)
    await session.commit()
    return Review(
        id=row.id,
        summary=row.summary,
        namespace=row.namespace,
        kind=row.kind,
        name=row.name,
        lines=lines,
        before=live.show(now, edits, False),
        after=live.show(result, edits, False),
        owners=live.managed_by(now),
        warnings=warnings,
        confirm_name=await production_name(session, registry, body.cluster_id),
        monthly=row.monthly,
        currency=currency,
        expires_at=(_aware(row.created_at) or datetime.now(UTC)) + REVIEW_FOR,
    )


async def _row(session: AsyncSession, change_id: str) -> CostChange:
    row = await session.get(CostChange, change_id)
    if row is None or row.org_id != DEFAULT_ORG:
        raise HTTPException(status_code=404, detail="No such change")
    return row


async def _note(
    session: AsyncSession, row: CostChange, who: str, action: str, detail: str, ok: bool
) -> None:
    await audit.record(
        session,
        who,
        action,
        target=_target(row),
        cluster_id=row.cluster_id,
        namespace=row.namespace,
        detail=detail,
        ok=ok,
    )


async def apply(
    session: AsyncSession,
    registry: ClusterRegistry,
    user: Principal,
    change_id: str,
    body: ApplyIn,
) -> Entry:
    """Send exactly what was reviewed. The patch is bound to the version that was reviewed, so
    a workload that changed in between is refused by the API server, not overwritten."""
    row = await _row(session, change_id)
    await allow_change(
        session,
        registry,
        user,
        row.cluster_id,
        row.namespace,
        body.confirm,
        APPLY,
        _target(row),
        permission="fix",
    )
    created = _aware(row.created_at) or datetime.now(UTC)
    if row.status != "review" or row.username != user.username:
        raise HTTPException(status_code=409, detail="This review was already used. Review again")
    if datetime.now(UTC) - created > REVIEW_FOR:
        raise HTTPException(status_code=409, detail="This review is too old. Review again")
    try:
        api = registry.api_client(row.cluster_id)
        await _cluster(live.send, api, _path(row.kind, row.namespace, row.name), row.ops)
    except RefusalError as exc:
        await _note(session, row, user.username, APPLY, f"Refused: {exc}", False)
        raise HTTPException(status_code=exc.status, detail=exc.shown) from None
    except Exception as exc:
        # Nobody knows whether it went through: the watch finds out from the object itself.
        await _note(session, row, user.username, APPLY, f"No answer: {describe_error(exc)}", False)
        raise HTTPException(
            status_code=502,
            detail=f"The cluster did not answer ({describe_error(exc)}). Check the workload "
            "before trying again",
        ) from None
    now = datetime.now(UTC)
    row.status, row.applied_at = "applied", now
    row.watch_until = now + timedelta(minutes=body.watch_minutes)
    row.ops = []
    await _note(session, row, user.username, APPLY, row.summary, True)
    await session.commit()
    return entry(row)


def regression(
    pods: list[dict[str, Any]], since: datetime, healthy_before: bool, now: datetime
) -> str | None:
    """Why the change should go back, from the pods that started after it; None when all is well.

    Out-of-memory kills always count. Restarts and pods that cannot be scheduled count only when
    the workload was healthy before, because otherwise they prove nothing about the change.
    """
    for pod in pods:
        meta, status = pod.get("metadata") or {}, pod.get("status") or {}
        try:
            created = datetime.fromisoformat(
                str(meta.get("creationTimestamp")).replace("Z", "+00:00")
            )
        except ValueError:
            continue
        if created < since - timedelta(seconds=5):
            continue  # a pod of the old template
        name = str(meta.get("name"))
        for c in status.get("containerStatuses") or []:
            for state in (c.get("state") or {}, c.get("lastState") or {}):
                if (state.get("terminated") or {}).get("reason") == "OOMKilled":
                    return f"{name} was killed for running out of memory"
            if not healthy_before:
                continue
            waiting = ((c.get("state") or {}).get("waiting") or {}).get("reason")
            if waiting == "CrashLoopBackOff" or int(c.get("restartCount") or 0) >= RESTARTS:
                return f"{name} keeps restarting ({int(c.get('restartCount') or 0)} times)"
        if healthy_before and status.get("phase") == "Pending" and now - created > UNSCHEDULED_FOR:
            for condition in status.get("conditions") or []:
                if (
                    condition.get("type") == "PodScheduled"
                    and condition.get("reason") == "Unschedulable"
                ):
                    return f"{name} does not fit on any node"
    return None


async def _back(session: AsyncSession, api: Any, row: CostChange, by: str, reason: str) -> None:
    """Write the old values back, if the fields still hold ours. ``by``: a person, or KubeiQ."""
    path = _path(row.kind, row.namespace, row.name)
    edits = _edits(row)
    now = datetime.now(UTC)
    try:
        for attempt in range(BACK_TRIES):
            obj = await _cluster(live.get, api, path)
            if not plan.holds(obj, edits, "after"):
                row.status, row.ended_at = "changed", now
                row.reason = "Someone changed these values since, so KubeiQ left them alone"
                await _note(session, row, by, REVERT, f"Not taken back: {row.reason}", False)
                await session.commit()
                return
            back = [Edit(at=e.at, before=e.after, after=e.before) for e in edits]
            ops, _ = plan.patch(obj, back)
            try:
                await _cluster(live.send, api, path, ops)
                break
            except RefusalError as exc:
                # A workload in the middle of a rollout gets a new version every second from
                # its own controller. Read it again; the check above still guards the fields.
                if str(exc) != live.CHANGED:
                    raise
                if attempt == BACK_TRIES - 1:
                    raise BusyError from None
                await asyncio.sleep(BACK_PAUSE)
    except RefusalError as exc:
        if "no longer exists" in str(exc):
            row.status, row.reason = "gone", "The workload was deleted"
        else:
            row.status, row.reason = "failed", f"{reason}. Taking it back was refused: {exc}"[:500]
        row.ended_at = now
        await _note(session, row, by, REVERT, row.reason or "", False)
        await session.commit()
        return
    row.status = "reverted" if by == KUBEIQ else "undone"
    row.ended_at, row.ended_by, row.reason = now, by, reason[:500]
    await _note(session, row, by, REVERT, f"{row.summary}. Taken back: {reason}", True)
    await session.commit()


async def undo(
    session: AsyncSession,
    registry: ClusterRegistry,
    user: Principal,
    change_id: str,
    confirm: str | None,
) -> Entry:
    row = await _row(session, change_id)
    await allow_change(
        session,
        registry,
        user,
        row.cluster_id,
        row.namespace,
        confirm,
        REVERT,
        _target(row),
        permission="fix",
    )
    if row.status not in IN_EFFECT:
        raise HTTPException(status_code=409, detail="This change is no longer in effect")
    try:
        api = registry.api_client(row.cluster_id)
        await _back(session, api, row, user.username, "Taken back by hand")
    except BusyError:
        raise HTTPException(
            status_code=409,
            detail="The workload is changing right now, so nothing was taken back. Try again "
            "in a moment",
        ) from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=describe_error(exc)) from None
    if row.status in ("changed", "failed"):
        raise HTTPException(status_code=409, detail=row.reason)
    return entry(row)


def _pods(api: Any, namespace: str, obj: dict[str, Any]) -> list[dict[str, Any]]:
    labels = ((obj.get("spec") or {}).get("selector") or {}).get("matchLabels") or {}
    if not labels:
        return []
    selector = ",".join(f"{k}={v}" for k, v in sorted(labels.items()))
    path = f"/api/v1/namespaces/{namespace}/pods"
    found = k8s.get_json(api, path, [("labelSelector", selector), ("limit", "500")])
    return list(found.get("items") or [])


async def check(
    session: AsyncSession, registry: ClusterRegistry, row: CostChange, now: datetime
) -> None:
    """One look at one applied change: take it back, keep it, or leave it for the next look."""
    api = registry.api_client(row.cluster_id)
    try:
        obj = await _cluster(live.get, api, _path(row.kind, row.namespace, row.name))
    except RefusalError as exc:
        if "no longer exists" in str(exc):
            row.status, row.ended_at, row.reason = "gone", now, "The workload was deleted"
            await session.commit()
        return
    edits = _edits(row)
    if not plan.holds(obj, edits, "after"):
        row.status, row.ended_at = "changed", now
        row.reason = "Someone changed these values since, so KubeiQ stopped watching"
        await session.commit()
        return
    applied = _aware(row.applied_at) or now
    pods = await asyncio.to_thread(_pods, api, row.namespace, obj)
    reason = regression(pods, applied, row.healthy_before, now)
    if reason:
        await _back(session, api, row, KUBEIQ, reason)
    elif now >= (_aware(row.watch_until) or now):
        row.status = "kept"
        await session.commit()


async def watch_once(registry: ClusterRegistry, now: datetime | None = None) -> int:
    """Look at every change that is still watched. Returns how many there were."""
    now = now or datetime.now(UTC)
    async with get_sessionmaker()() as session:
        ids = (
            await session.scalars(
                select(CostChange.id).where(
                    CostChange.org_id == DEFAULT_ORG, CostChange.status == "applied"
                )
            )
        ).all()
    for change_id in ids:
        # Its own session: one cluster that does not answer leaves the others alone.
        async with get_sessionmaker()() as session:
            row = await session.get(CostChange, change_id)
            if row is None or row.status != "applied":
                continue
            try:
                await check(session, registry, row, now)
            except Exception as exc:
                # No answer, or the workload was busy: look again next time. The watch does
                # not run out while a regression is waiting to be taken back.
                logger.debug("Watching {} failed: {}", change_id, describe_error(exc))
    async with get_sessionmaker()() as session:
        await session.execute(
            delete(CostChange).where(
                CostChange.status == "review", CostChange.created_at < now - REVIEW_FOR
            )
        )
        await session.execute(delete(CostChange).where(CostChange.created_at < now - KEEP))
        await session.commit()
    return len(ids)


async def watch_forever(registry: ClusterRegistry) -> None:
    while True:
        try:
            await watch_once(registry)
        except Exception:
            logger.exception("Watching right-sizing changes failed")
        await asyncio.sleep(WATCH_SECONDS)


async def ledger(
    session: AsyncSession, cluster_id: str, namespaces: set[str] | None, currency: str
) -> Ledger:
    rows = (
        await session.scalars(
            select(CostChange)
            .where(
                CostChange.org_id == DEFAULT_ORG,
                CostChange.cluster_id == cluster_id,
                CostChange.status != "review",
            )
            .order_by(CostChange.applied_at.desc())
            .limit(500)
        )
    ).all()
    entries = [entry(r) for r in rows if namespaces is None or r.namespace in namespaces]
    return Ledger(
        cluster_id=cluster_id,
        currency=currency,
        in_effect_monthly=sum(e.monthly for e in entries if e.status in IN_EFFECT),
        saved=sum(e.saved for e in entries),
        entries=entries,
    )
