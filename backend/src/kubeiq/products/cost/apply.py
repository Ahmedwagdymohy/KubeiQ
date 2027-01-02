"""Applying a right-sizing recommendation, watching it, and taking it back (ADR 0063).

A change to a cluster, so it passes the one gate every change passes (ADR 0009): changes are on,
the person may fix here, production names are typed, every attempt is recorded. The browser names
a workload and nothing else. The server works the recommendation out again, plans it on the live
object, has the API server try it (dry run) and keeps the exact edits. Applying names that review.

After a change KubeiQ watches the workload. If the pods of this rollout are killed for memory,
keep restarting or cannot be scheduled, and the change could be the cause, the old values go back
by themselves. Each change is a line in the savings ledger, which counts a saving only for the
hours KubeiQ saw the values still in place and the workload running.

Every step is written down before it is taken: a change is "applying" and in the activity log
before it is sent, so an answer that never came is still watched and settled.
"""

import asyncio
import hashlib
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass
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
from kubeiq.core.products import Holding
from kubeiq.core.times import UtcDatetime
from kubeiq.db.models import DEFAULT_ORG, CostChange
from kubeiq.db.session import get_sessionmaker
from kubeiq.fixes import live, plan
from kubeiq.fixes.live import Owner, RefusalError
from kubeiq.fixes.plan import Edit
from kubeiq.notifications import outbox
from kubeiq.notifications.models import Alert, RuleId
from kubeiq.products.cost import guard, lease
from kubeiq.products.cost.prices import HOURS_PER_MONTH
from kubeiq.products.cost.rightsize import Amount, Recommendation
from kubeiq.settings.service import changes_enabled
from kubeiq.usage.quantity import parse

APPLY = "cost.rightsize"
REVERT = "cost.rightsize.revert"
WATCH = "cost.rightsize.watch"  # what the watch found, when it changed nothing
RULE: RuleId = "cost.revert"  # the routine news: off until someone turns it on
STUCK: RuleId = "cost.stuck"  # a change KubeiQ could not take back: on by default
KUBEIQ = "KubeiQ"  # who took a change back when nobody did
REVIEW_FOR = timedelta(minutes=10)
WATCH_SECONDS = 60
UNSCHEDULED_FOR = timedelta(minutes=5)
RESTARTS = 3  # of one container of a new pod: it does not stay up
KEEP = timedelta(days=400)
BACK_TRIES = 5
BACK_PAUSE = 0.5  # seconds
MIN_WATCH_MINUTES = 30
SETTLE_AFTER = timedelta(minutes=2)  # an unanswered change that is not there by then never came
RECHECK = timedelta(hours=1)  # how often a change in effect is looked at again
PAGE = 500
MAX_PAGES = 10
_REVISION = "deployment.kubernetes.io/revision"


class BusyError(Exception):
    """The workload was written by something else every time KubeiQ tried. Nothing changed, and
    the next try may get through."""


Status = Literal[
    "review",  # planned and tried, nothing changed yet
    "applying",  # sent, and the cluster has not said whether it took it
    "applied",  # in the cluster, and watched
    "kept",  # the watch ended with nothing wrong
    "reverted",  # KubeiQ took it back after a regression
    "undone",  # a person took it back
    "changed",  # someone else changed the same fields since: no longer KubeiQ's to judge
    "gone",  # the workload was deleted
    "failed",  # taking it back did not work: a person has to look
    "dropped",  # the cluster never took it
]
IN_EFFECT = ("applied", "kept")
WATCHED = ("applying", "applied")


class ReviewIn(BaseModel):
    cluster_id: str = Field(min_length=1, max_length=512)
    namespace: str = Field(min_length=1, max_length=253)
    kind: Literal["Deployment", "StatefulSet", "DaemonSet"]
    name: str = Field(min_length=1, max_length=253)


class ApplyIn(BaseModel):
    confirm: str | None = Field(default=None, max_length=128)
    # How long KubeiQ watches the workload and takes the change back if it gets worse.
    watch_minutes: int = Field(default=60, ge=MIN_WATCH_MINUTES, le=1440)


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
    # So far: only hours KubeiQ saw the values in place and the workload running. Never more.
    saved: float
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
    # Both only of entries in ``currency``: amounts in different currencies are never added up.
    in_effect_monthly: float  # what the changes still in the cluster save a month
    saved: float  # so far, by every change for as long as it was seen in effect
    other_currencies: list[str] = []  # entries in these are listed, not counted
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
            # Not in the template: a sidecar a webhook adds to each pod (istio-proxy), or a
            # container that was removed. There is nothing of it to write here.
            continue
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
                known = now
                if now is None and section == "requests":
                    # A template with a limit and no request: Kubernetes runs the pod with
                    # the limit as its request, and that is what the recommendation saw.
                    known = plan.read(obj, [*base, "limits", resource])
                if not _same(known, seen):
                    raise plan.PlanError(
                        "The workload changed since this was recommended. Load the page again",
                        stale=True,
                    )
                edits.append(Edit(at=at, before=now, after=say(new)))
    if not edits:
        raise plan.PlanError("There is nothing to change on this workload")
    return edits


def saving(recs: list[Recommendation], edits: list[Edit]) -> float:
    """What the change saves a month: only of containers it writes. One that is not in the
    template (a sidecar a webhook adds) keeps its values, so its recommendation saves nothing."""
    written = {part for e in edits for part in e.at if part.startswith("name=")}
    return sum(r.monthly for r in recs if f"name={r.container}" in written)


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


def entry(row: CostChange) -> Entry:
    applied, ended = _aware(row.applied_at), _aware(row.ended_at)
    return Entry(
        id=row.id,
        namespace=row.namespace,
        kind=row.kind,
        name=row.name,
        summary=row.summary,
        lines=lines_of(_edits(row)),
        status=cast(Status, row.status),
        monthly=row.monthly,
        saved=row.saved or 0.0,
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
    if blocked := next((r.blocked for r in recs if r.blocked), None):
        raise HTTPException(status_code=422, detail=blocked)
    try:
        api = registry.api_client(body.cluster_id)
        path = _path(body.kind, body.namespace, body.name)
        now = await _cluster(live.get, api, path)
        if guard.is_ours(body.namespace, now):
            raise plan.PlanError("This is part of KubeiQ. KubeiQ does not resize itself")
        if stuck := _no_rollout(body.kind, now):
            raise plan.PlanError(stuck)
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
        monthly=saving(recs, edits),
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


def _clock(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")) if value else None
    except ValueError:
        return None


def template_hash(obj: dict[str, Any]) -> str:
    """The pod template as it is stored. It changes with every rollout anyone starts."""
    template = (obj.get("spec") or {}).get("template") or {}
    return hashlib.sha256(json.dumps(template, sort_keys=True, default=str).encode()).hexdigest()


def _no_rollout(kind: str, obj: dict[str, Any]) -> str | None:
    """Why new values would reach no pod: KubeiQ could neither watch nor count such a change."""
    spec = obj.get("spec") or {}
    if kind == "Deployment" and spec.get("paused"):
        return "This Deployment is paused, so its pods would keep the old values. Resume it first"
    strategy = (spec.get("updateStrategy") or {}).get("type")
    if kind in ("StatefulSet", "DaemonSet") and strategy == "OnDelete":
        return (
            f"This {kind} replaces its pods only when someone deletes them (OnDelete), so the "
            "new values would reach no pod. Change it with your own rollout"
        )
    return None


def _landed(row: CostChange, obj: dict[str, Any], now: datetime) -> None:
    """The change is in the cluster. Its time is the cluster's own, because the pods it is
    compared with carry the cluster's clock too."""
    row.status, row.ops = "applied", []
    row.applied_at = _clock(live.written_at(obj)) or now
    row.template_hash = template_hash(obj)
    row.accrued_at = now


async def _tell(
    session: AsyncSession, row: CostChange, what: str, title: str, text: str, rule: RuleId = RULE
) -> None:
    """Leave a message for the notification channels."""
    alert = Alert(
        key=f"{rule}:{row.id}:{what}",
        rule=rule,
        cluster_id=row.cluster_id,
        cluster=None,
        title=title,
        text=text,
        link="/cost#rightsizing",
    )
    await outbox.put(session, alert)


def undo_commands(row: CostChange) -> list[str]:
    """What puts the old values back by hand. Fields that were not set before cannot be said in
    one command and are left out."""
    per: dict[str, dict[str, list[str]]] = {}
    for e in _edits(row):
        if e.before is None:
            continue
        container = next(x for x in e.at if x.startswith("name=")).removeprefix("name=")
        per.setdefault(container, {}).setdefault(e.at[-2], []).append(f"{e.at[-1]}={e.before}")
    return [
        f"kubectl -n {row.namespace} set resources {row.kind.lower()}/{row.name} -c {container} "
        + " ".join(f"--{section}={','.join(values)}" for section, values in sorted(parts.items()))
        for container, parts in per.items()
    ]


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
    try:
        async with lease.only(f"change:{row.id}"):
            await session.refresh(row)
            return await _apply(session, registry, user, row, body)
    except lease.BusyError:
        raise HTTPException(status_code=409, detail="This change is being applied now") from None


async def _apply(
    session: AsyncSession,
    registry: ClusterRegistry,
    user: Principal,
    row: CostChange,
    body: ApplyIn,
) -> Entry:
    created = _aware(row.created_at) or datetime.now(UTC)
    if row.status != "review" or row.username != user.username:
        raise HTTPException(status_code=409, detail="This review was already used. Review again")
    if datetime.now(UTC) - created > REVIEW_FOR:
        raise HTTPException(status_code=409, detail="This review is too old. Review again")
    # Written down before it is sent: whatever happens to the answer, the change is known,
    # in the activity log, and watched.
    now = datetime.now(UTC)
    ops = list(row.ops)
    row.status, row.applied_at = "applying", now
    row.watch_until = now + timedelta(minutes=body.watch_minutes)
    await session.commit()
    if await guard.being_fixed(
        session, row.cluster_id, row.namespace, f"{row.kind}/{row.namespace}/{row.name}"
    ):
        row.status, row.applied_at, row.watch_until = "review", None, None
        await session.commit()
        raise HTTPException(
            status_code=409,
            detail="KubeiQ is checking an automatic fix of this workload. Try again later",
        )
    await _note(session, row, user.username, APPLY, f"Sending: {row.summary}", True)
    await session.commit()
    try:
        api = registry.api_client(row.cluster_id)
        result = await _cluster(live.send, api, _path(row.kind, row.namespace, row.name), ops)
    except RefusalError as exc:
        # A clear no: nothing changed.
        row.status, row.applied_at, row.watch_until = "review", None, None
        await _note(session, row, user.username, APPLY, f"Refused: {exc}", False)
        await session.commit()
        raise HTTPException(status_code=exc.status, detail=exc.shown) from None
    except Exception as exc:
        # Nobody knows whether it went through. It stays "applying": the watch reads the
        # workload and settles it either way.
        row.ops = []
        await _note(session, row, user.username, APPLY, f"No answer: {describe_error(exc)}", False)
        await session.commit()
        raise HTTPException(
            status_code=502,
            detail=f"The cluster did not answer ({describe_error(exc)}). KubeiQ keeps checking "
            "the workload and shows in the ledger whether the change went through",
        ) from None
    _landed(row, result, datetime.now(UTC))
    await _note(session, row, user.username, APPLY, row.summary, True)
    await session.commit()
    return entry(row)


@dataclass(frozen=True)
class Effect:
    """What a change could cause. A change that only raised values cannot be why a pod runs out
    of memory; one that only lowered them cannot be why a pod fits on no node."""

    memory_lowered: bool = True
    lowered: bool = True
    raised: bool = True


def effect_of(edits: list[Edit]) -> Effect:
    memory_lowered = lowered = raised = False
    for e in edits:
        limit = e.at[-2] == "limits"
        if e.before is None or e.after is None:
            # A new limit holds the container tighter; a new request asks the node for more.
            down, up = limit and e.after is not None, not limit and e.after is not None
        else:
            before, after = parse(e.before), parse(e.after)
            down, up = after < before, after > before
        lowered, raised = lowered or down, raised or (up and not limit)
        memory_lowered = memory_lowered or (down and e.at[-1] == "memory")
    return Effect(memory_lowered=memory_lowered, lowered=lowered, raised=raised)


def regression(
    pods: list[dict[str, Any]],
    since: datetime,
    healthy_before: bool,
    now: datetime,
    effect: Effect | None = None,
) -> str | None:
    """Why the change should go back, from the pods of its rollout; None when all is well.

    Only what the change could have caused counts (``effect``). Restarts and pods that cannot be
    scheduled count only when the workload was healthy before, because otherwise they prove
    nothing about the change.
    """
    effect = effect or Effect()
    for pod in pods:
        meta, status = pod.get("metadata") or {}, pod.get("status") or {}
        created = _clock(meta.get("creationTimestamp"))
        if created is None or created < since - timedelta(seconds=5):
            continue  # a pod of the old template
        name = str(meta.get("name"))
        for c in status.get("containerStatuses") or []:
            for state in (c.get("state") or {}, c.get("lastState") or {}):
                killed = (state.get("terminated") or {}).get("reason") == "OOMKilled"
                if killed and effect.memory_lowered:
                    return f"{name} was killed for running out of memory"
            if not (healthy_before and effect.lowered):
                continue
            waiting = ((c.get("state") or {}).get("waiting") or {}).get("reason")
            if waiting == "CrashLoopBackOff" or int(c.get("restartCount") or 0) >= RESTARTS:
                return f"{name} keeps restarting ({int(c.get('restartCount') or 0)} times)"
        late = status.get("phase") == "Pending" and now - created > UNSCHEDULED_FOR
        if healthy_before and effect.raised and late:
            for condition in status.get("conditions") or []:
                if (
                    condition.get("type") == "PodScheduled"
                    and condition.get("reason") == "Unschedulable"
                ):
                    return f"{name} does not fit on any node"
    return None


async def _end(
    session: AsyncSession,
    row: CostChange,
    status: Status,
    reason: str,
    now: datetime,
    *,
    by: str = KUBEIQ,
    action: str = WATCH,
    ok: bool = True,
) -> None:
    """Move a change to a state it stays in, and say so in the activity log."""
    row.status, row.reason = status, reason[:500]
    if status != "kept":
        row.ended_at = now
    await _note(session, row, by, action, f"{row.summary}. {reason}"[:2000], ok)
    await session.commit()


async def _needs_person(session: AsyncSession, row: CostChange, why: str, now: datetime) -> None:
    by_hand = "; ".join(undo_commands(row)) or "set the old values again"
    await _tell(
        session,
        row,
        "failed",
        f"A right-sizing change of {row.name} needs a person",
        f"{why}. To put the old values back by hand: {by_hand}",
        STUCK,
    )
    await _end(session, row, "failed", why, now, action=REVERT, ok=False)


async def _back(session: AsyncSession, api: Any, row: CostChange, by: str, reason: str) -> None:
    """Write the old values back, if the fields still hold ours. ``by``: a person, or KubeiQ."""
    path = _path(row.kind, row.namespace, row.name)
    edits = _edits(row)
    now = datetime.now(UTC)
    try:
        for attempt in range(BACK_TRIES):
            obj = await _cluster(live.get, api, path)
            if not plan.holds(obj, edits, "after"):
                why = "Someone changed these values since, so KubeiQ left them alone"
                await _end(session, row, "changed", why, now, by=by, action=REVERT, ok=False)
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
            await _end(session, row, "gone", "The workload was deleted", now, by=by)
        else:
            await _needs_person(
                session, row, f"{reason}. Taking it back was refused: {exc}"[:500], now
            )
        return
    row.status = "reverted" if by == KUBEIQ else "undone"
    row.ended_at, row.ended_by, row.reason = now, by, reason[:500]
    await _note(session, row, by, REVERT, f"{row.summary}. Taken back: {reason}", True)
    if by == KUBEIQ:
        await _tell(
            session,
            row,
            "reverted",
            f"KubeiQ took a right-sizing change of {row.name} back",
            f"{reason}. The old values are in place again: {row.summary}",
        )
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
    busy = HTTPException(
        status_code=409,
        detail="The workload is changing right now, so nothing was taken back. Try again "
        "in a moment",
    )
    try:
        async with lease.only(f"change:{row.id}"):
            await session.refresh(row)
            if row.status not in IN_EFFECT:
                raise HTTPException(status_code=409, detail="This change is no longer in effect")
            api = registry.api_client(row.cluster_id)
            await _back(session, api, row, user.username, "Taken back by hand")
    except (BusyError, lease.BusyError):
        raise busy from None
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=describe_error(exc)) from None
    if row.status in ("changed", "failed"):
        raise HTTPException(status_code=409, detail=row.reason)
    return entry(row)


def _owned_by(item: dict[str, Any], uids: set[str]) -> bool:
    owners = (item.get("metadata") or {}).get("ownerReferences") or []
    return any(o.get("uid") in uids for o in owners)


def _listed(api: Any, path: str, selector: str | None) -> list[dict[str, Any]]:
    """Every item, a page at a time, up to a bound."""
    found: list[dict[str, Any]] = []
    token: str | None = None
    for _ in range(MAX_PAGES):
        query = [("limit", str(PAGE))]
        if selector:
            query.append(("labelSelector", selector))
        if token:
            query.append(("continue", token))
        page = k8s.get_json(api, path, query)
        found += page.get("items") or []
        token = (page.get("metadata") or {}).get("continue")
        if not token:
            break
    return found


def _pods(api: Any, kind: str, namespace: str, obj: dict[str, Any]) -> list[dict[str, Any]]:
    """The pods of the workload's present rollout, found by who owns them. Labels only narrow
    the read: other workloads may carry the same labels, and a selector need not have any."""
    meta = obj.get("metadata") or {}
    labels = ((obj.get("spec") or {}).get("selector") or {}).get("matchLabels") or {}
    selector = ",".join(f"{k}={v}" for k, v in sorted(labels.items())) or None
    owners = {str(meta.get("uid"))}
    if kind == "Deployment":
        revision = (meta.get("annotations") or {}).get(_REVISION)
        sets = _listed(api, f"/apis/apps/v1/namespaces/{namespace}/replicasets", selector)
        owners = {
            str(rs["metadata"].get("uid"))
            for rs in sets
            if _owned_by(rs, owners)
            and (rs["metadata"].get("annotations") or {}).get(_REVISION) == revision
        }
    pods = [
        p
        for p in _listed(api, f"/api/v1/namespaces/{namespace}/pods", selector)
        if _owned_by(p, owners)
    ]
    revision = (obj.get("status") or {}).get("updateRevision")
    if kind == "StatefulSet" and revision:
        pods = [
            p
            for p in pods
            if ((p.get("metadata") or {}).get("labels") or {}).get("controller-revision-hash")
            == revision
        ]
    return pods


async def check(
    session: AsyncSession, registry: ClusterRegistry, row: CostChange, now: datetime
) -> None:
    """One look at one watched change: settle it, take it back, keep it, or leave it for the
    next look. With cluster changes turned off it writes nothing to the cluster."""
    api = registry.api_client(row.cluster_id)
    try:
        obj = await _cluster(live.get, api, _path(row.kind, row.namespace, row.name))
    except RefusalError as exc:
        if "no longer exists" in str(exc):
            await _end(session, row, "gone", "The workload was deleted", now)
        return
    edits = _edits(row)
    sent = _aware(row.applied_at) or now
    if row.status == "applying":
        if plan.holds(obj, edits, "after"):
            _landed(row, obj, now)
            sent = _aware(row.applied_at) or now  # the cluster's time of the change, not ours
            await _note(session, row, KUBEIQ, WATCH, f"{row.summary}. It went through", True)
            await session.commit()
        elif now - sent < SETTLE_AFTER:
            return  # the request may still be on its way
        else:
            await _end(session, row, "dropped", "The cluster never took this change", now)
            return
    if not plan.holds(obj, edits, "after"):
        why = "Someone changed these values since, so KubeiQ stopped watching"
        await _end(session, row, "changed", why, now)
        return
    if row.template_hash and template_hash(obj) != row.template_hash:
        why = (
            "Another rollout changed this workload during the watch. Its pods are no longer "
            "the ones KubeiQ's change made, so KubeiQ stopped watching and left the values"
        )
        await _end(session, row, "kept", why, now)
        return
    pods = await asyncio.to_thread(_pods, api, row.kind, row.namespace, obj)
    reason = regression(pods, sent, row.healthy_before, now, effect_of(edits))
    if reason and not await changes_enabled(session):
        await _needs_person(
            session,
            row,
            f"{reason}. Cluster changes are turned off, so KubeiQ did not take it back",
            now,
        )
    elif reason:
        await _back(session, api, row, KUBEIQ, reason)
    elif now >= (_aware(row.watch_until) or now):
        await _end(session, row, "kept", "The watch ended with nothing wrong", now)


def _running_share(kind: str, obj: dict[str, Any]) -> float:
    """How much of the workload runs with the new values: 0 when it is scaled to zero (asleep),
    paused, or its rollout never happened."""
    spec, status = obj.get("spec") or {}, obj.get("status") or {}
    if spec.get("paused"):
        return 0.0
    if kind == "DaemonSet":
        wanted = status.get("desiredNumberScheduled") or 0
        updated = status.get("updatedNumberScheduled") or 0
    else:
        wanted = 1 if spec.get("replicas") is None else spec["replicas"]
        updated = status.get("updatedReplicas") or 0
    return min(updated / wanted, 1.0) if wanted > 0 else 0.0


async def accrue(
    session: AsyncSession, registry: ClusterRegistry, row: CostChange, now: datetime
) -> None:
    """Look at a change in effect again and count what it saved since the last look. Nothing is
    counted for time KubeiQ did not look, for a workload at zero, or once the values are gone."""
    api = registry.api_client(row.cluster_id)
    try:
        obj = await _cluster(live.get, api, _path(row.kind, row.namespace, row.name))
    except RefusalError as exc:
        if "no longer exists" in str(exc):
            await _end(session, row, "gone", "The workload was deleted", now)
        return
    if not plan.holds(obj, _edits(row), "after"):
        if row.status == "kept":  # a watched one is settled by ``check``
            why = "These values were changed since, so the saving is no longer counted"
            await _end(session, row, "changed", why, now)
        return
    last = _aware(row.accrued_at)
    if last is not None:
        most = 2 * RECHECK.total_seconds()  # a longer gap is time nobody looked
        hours = min(max((now - last).total_seconds(), 0.0), most) / 3600
        row.saved = (row.saved or 0.0) + (
            row.monthly * hours * _running_share(row.kind, obj) / HOURS_PER_MONTH
        )
    row.accrued_at = now
    await session.commit()


async def _each(
    registry: ClusterRegistry,
    ids: list[str],
    statuses: tuple[str, ...],
    act: Callable[..., Any],
    now: datetime,
) -> None:
    for change_id in ids:
        # Its own session: one cluster that does not answer leaves the others alone.
        async with get_sessionmaker()() as session:
            try:
                async with lease.only(f"change:{change_id}"):
                    row = await session.get(CostChange, change_id, populate_existing=True)
                    if row is None or row.status not in statuses:
                        continue
                    try:
                        await act(session, registry, row, now)
                    except BusyError:
                        await session.rollback()
                        row = await session.get(CostChange, change_id, populate_existing=True)
                        said = "The workload is changing, so the old values are not back yet"
                        if row is not None and row.reason != said:
                            row.reason = said
                            await _note(
                                session, row, KUBEIQ, REVERT, f"{said}. Trying again", False
                            )
                            await session.commit()
            except lease.BusyError:
                continue  # a person, or another copy of KubeiQ, is on it
            except Exception as exc:
                # No answer: look again next time. The watch does not run out while a
                # regression is waiting to be taken back.
                logger.debug("Watching {} failed: {}", change_id, describe_error(exc))


async def watch_once(registry: ClusterRegistry, now: datetime | None = None) -> int:
    """Look at every change that is still watched, and once an hour at every change still in
    effect. Returns how many were watched."""
    now = now or datetime.now(UTC)
    async with get_sessionmaker()() as session:
        mine = CostChange.org_id == DEFAULT_ORG
        watched = list(
            (
                await session.scalars(
                    select(CostChange.id).where(mine, CostChange.status.in_(WATCHED))
                )
            ).all()
        )
        due = list(
            (
                await session.scalars(
                    select(CostChange.id).where(
                        mine,
                        CostChange.status.in_(IN_EFFECT),
                        CostChange.accrued_at.is_(None) | (CostChange.accrued_at <= now - RECHECK),
                    )
                )
            ).all()
        )
    await _each(registry, watched, WATCHED, check, now)
    await _each(registry, due, IN_EFFECT, accrue, now)
    async with get_sessionmaker()() as session:
        await session.execute(
            delete(CostChange).where(
                CostChange.status == "review", CostChange.created_at < now - REVIEW_FOR
            )
        )
        await session.execute(delete(CostChange).where(CostChange.created_at < now - KEEP))
        await session.commit()
    return len(watched)


async def holding(session: AsyncSession, cluster_ids: set[str] | None = None) -> list[Holding]:
    """Changes KubeiQ still watches and would take back, with the commands that do it by hand."""
    rows = (
        await session.scalars(
            select(CostChange)
            .where(CostChange.org_id == DEFAULT_ORG, CostChange.status.in_(WATCHED))
            .execution_options(populate_existing=True)  # as the database has it now
        )
    ).all()
    return [
        Holding(
            product="cost",
            cluster_id=row.cluster_id,
            what=f"A right-sizing change of {row.namespace}/{row.name} is still watched",
            restore=undo_commands(row),
        )
        for row in rows
        if cluster_ids is None or row.cluster_id in cluster_ids
    ]


async def release(
    session: AsyncSession, registry: ClusterRegistry, cluster_ids: set[str] | None, by: str
) -> list[Holding]:
    """Settle every watched change before KubeiQ stops making changes: one last look, which takes
    back what got worse, then the watch ends. Returns what could not be looked at."""
    now = datetime.now(UTC)
    found = await session.execute(
        select(CostChange.id, CostChange.name, CostChange.cluster_id).where(
            CostChange.org_id == DEFAULT_ORG, CostChange.status.in_(WATCHED)
        )
    )
    for change_id, name, cluster_id in found.all():
        if cluster_ids is not None and cluster_id not in cluster_ids:
            continue
        try:
            async with lease.only(f"change:{change_id}"):
                row = await session.get(CostChange, change_id, populate_existing=True)
                if row is None:
                    continue
                if row.status in WATCHED:
                    await check(session, registry, row, now)
                if row.status == "applied":
                    why = f"{by} stopped KubeiQ's changes here, so the watch ended early"
                    await _end(session, row, "kept", why, now, by=by)
        except Exception as exc:
            await session.rollback()
            logger.warning("Could not settle {}: {}", name, describe_error(exc))
    return await holding(session, cluster_ids)


async def watch_forever(registry: ClusterRegistry) -> None:
    while True:
        try:
            # One copy of KubeiQ watches; another takes over if it stops.
            if await lease.take("loop:watch", 3 * WATCH_SECONDS):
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
    mine = [e for e in entries if e.currency == currency]
    return Ledger(
        cluster_id=cluster_id,
        currency=currency,
        in_effect_monthly=sum(e.monthly for e in mine if e.status in IN_EFFECT),
        saved=sum(e.saved for e in mine),
        other_currencies=sorted({e.currency for e in entries} - {currency}),
        entries=entries,
    )
