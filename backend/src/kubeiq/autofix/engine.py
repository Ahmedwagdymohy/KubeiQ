"""Automatic fixes (ADR 0070): from what Watch found to a change that is kept or put back.

Nothing here writes to a cluster itself. A run is an Apply Fix (`fixes/service.py`), made by an
account that may fix in one namespace, behind the same gate as a person. This file decides whether
to start one, and what to do with the answer.
"""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException
from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from loguru import logger
from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.agent.diagnosis import Diagnosis, DiagnosisReport
from kubeiq.agent.service import diagnose
from kubeiq.auth import repository as audit
from kubeiq.auth.access import Access, Grant, with_included
from kubeiq.auth.changes import production_name
from kubeiq.auth.deps import Principal
from kubeiq.autofix import blast, delivery, policy
from kubeiq.autofix.models import ALLOWED
from kubeiq.clusters import meta
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.kube import InvalidPathError, resource_path
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.collectors.models import Scope
from kubeiq.core.config import get_settings
from kubeiq.db.models import DEFAULT_ORG, AutofixRun, Fix, Investigation
from kubeiq.db.session import get_sessionmaker
from kubeiq.detectors.changes import (
    WORKLOADS,
    Change,
    SetIngressBackend,
    SetProbePort,
    SetResource,
    SetScaleTarget,
    SetSelector,
)
from kubeiq.fixes import live, plan
from kubeiq.fixes import service as fixes
from kubeiq.fixes.verify import checker
from kubeiq.investigations import repository as investigations
from kubeiq.notifications import outbox
from kubeiq.notifications.engine import link
from kubeiq.notifications.models import Alert
from kubeiq.security.text import clean
from kubeiq.settings.ai import effective_settings

ACTION = "autofix"
ACTOR = "kubeiq-autofix"  # the name every automatic change is recorded under
ACTOR_ID = "autofix"  # not a user id: nobody can sign in as it
SCAN_TIMEOUT = 120
OWNER_TIMEOUT = 30
LIST_LIMIT = 200
LIST_PAGES = 10  # a namespace with more objects of a kind than this is not answered for
# An object's version moves with every status update, and a workload that keeps crashing has many.
# A fix is bound to the version it was checked at, so it is checked and reviewed again this often
# before KubeiQ gives up until the next scan.
APPLY_TRIES = 3
# A run says it is alive every BEAT while it works. One that has been silent for STALE was cut
# short, by a restart or a crash. A second copy of KubeiQ leaves the ones that still speak alone.
BEAT = timedelta(seconds=30)
STALE = timedelta(minutes=6)
KEEP = timedelta(days=400)  # an ended run; an evidence report covers up to a year
UNDO_WAIT = 60  # seconds, for someone else's undo of the same fix to finish
_READS: dict[str, tuple[str, str, str]] = {
    **plan.PATHS,
    "Pod": ("", "v1", "pods"),
    "ReplicaSet": ("apps", "v1", "replicasets"),
}
_considering = asyncio.Lock()  # one scan at a time decides: the limits are counted, then used
_NOT_KEPT = {
    "failing": "The problem was still there after the fix",
    "other": "The workload had another problem after the fix",
    "unknown": "KubeiQ could not tell within three minutes whether the fix worked",
    "checking": "The check did not finish",
}


class Stop(Exception):  # noqa: N818 - an outcome, not an error
    """A run ends here, with a status and the sentence that is recorded."""

    def __init__(self, status: str, why: str) -> None:
        super().__init__(why)
        self.status = status


def actor(cluster_id: str, namespace: str) -> Principal:
    """Who an automatic fix is made by: allowed to fix in this one namespace, nothing else."""
    grant = Grant(cluster_id, frozenset({namespace}), ACTOR_ID, with_included(["fix"]))
    return Principal(ACTOR_ID, ACTOR, "user", Access(grants=(grant,)))


def eligible(diagnosis: Diagnosis) -> Change | None:
    """The change of a diagnosis when it may run without a person: from a rule, of an allowed
    kind, complete. Anything a model said, or that needs a value, is never eligible."""
    change = diagnosis.change
    if diagnosis.source != "rules" or change is None or not diagnosis.problem:
        return None
    if change.type not in ALLOWED or plan.ask(change) is not None:
        return None
    if isinstance(change, SetProbePort) and not change.refused:
        # The port the container declares is only a note in its spec. The probe is moved on its
        # own only when its present port refuses the connection (ADR 0070, point 5a).
        return None
    if isinstance(change, SetResource) and not (
        change.section == "limits" and change.resource == "memory" and change.container
    ):
        # Only the limit of a container that was killed at it. A request set to a constant, or to
        # half a node, is a guess a person must make (ADR 0070, point 5).
        return None
    return change


def frozen(change: Change) -> str:
    """A change as stored on its run: what is compared before anything is applied."""
    return change.model_dump_json()


def describe(change: Change) -> str:
    """The change in a sentence, for a message. Values were read from the cluster."""

    def v(value: object) -> str:
        return clean(value if value is not None else "not set", 120)

    if isinstance(change, SetProbePort):
        text = f"Point the {change.probe} probe of container {v(change.container)} at port "
        return text + f"{change.port} (was {change.was})"
    if isinstance(change, SetResource):
        where = f"container {v(change.container)}" if change.container else "every container"
        amount = f"{change.resource} {change.section.removesuffix('s')}"
        return f"Set the {amount} of {where} to {v(change.value)} (was {v(change.was)})"
    if isinstance(change, SetSelector):
        return (
            f"Set the Service's selector {v(change.key)} to {v(change.value)} (was {v(change.was)})"
        )
    if isinstance(change, SetScaleTarget):
        return f"Point the autoscaler at {v(change.value)} (was {v(change.was)})"
    if isinstance(change, SetIngressBackend):
        return f"Send the Ingress's traffic to Service {v(change.value)} (was {v(change.was)})"
    return "A fix"


# --- From a Watch scan to a run ---------------------------------------------------------------


async def consider(
    registry: ClusterRegistry, report: DiagnosisReport, now: datetime | None = None
) -> list[str]:
    """Look at one Watch scan of a cluster. Returns the runs to start now; those that wait for a
    person are stored and announced. Never raises: Watch goes on without it."""
    try:
        async with _considering, get_sessionmaker()() as session:
            return await _consider(session, registry, report, now or datetime.now(UTC))
    except Exception as exc:
        logger.warning("Automatic fixes: {} was not looked at: {}", report.cluster_id, exc)
        await _note_failure(report.cluster_id, exc)
        return []


async def _note_failure(cluster_id: str, exc: Exception) -> None:
    """A scan that could not be looked at is on record, not only in the log."""
    try:
        async with get_sessionmaker()() as session:
            await audit.record(
                session,
                ACTOR,
                ACTION,
                cluster_id=cluster_id,
                detail=f"A scan was not looked at: {describe_error(exc)}"[:2000],
                ok=False,
            )
    except Exception as again:
        logger.warning("Automatic fixes: the failure was not recorded: {}", again)


async def _strangers(
    registry: ClusterRegistry, cluster_id: str, change: Change, affected: list[str]
) -> str | None:
    """Why a finding is not proven to come from its workload's own pods, or None (blast.owned).

    Asked before anything is stored: a pod that only looks like the workload's must not get a
    request in front of an editor, a message, a place in the hourly limit or the workload's one
    try of the day."""
    target = change.target
    if target.kind not in WORKLOADS:
        return None

    def look() -> str | None:
        api = registry.api_client(cluster_id)
        obj = live.get(api, plan.path_of(target))
        return blast.owned(target.kind, obj, affected, _reader(api, target.namespace))

    try:
        return await asyncio.wait_for(asyncio.to_thread(look), OWNER_TIMEOUT)
    except Exception as exc:
        return f"its pods could not be checked: {describe_error(exc)}"


async def _consider(
    session: AsyncSession, registry: ClusterRegistry, report: DiagnosisReport, now: datetime
) -> list[str]:
    await expire(session, now)
    if not await policy.is_on(session):
        return []
    paused = (await policy.load(session)).paused
    cluster_id = report.cluster_id
    production = (await meta.get(session, cluster_id)).production
    start: list[str] = []
    for diagnosis in report.diagnoses:
        change = eligible(diagnosis)
        if change is None:
            continue
        namespace = change.target.namespace
        rule = await policy.rule_for(session, cluster_id, namespace, change.type)
        if rule is None or rule.project_id in paused:
            continue
        run = AutofixRun(
            project_id=rule.project_id,
            cluster_id=cluster_id,
            namespace=namespace,
            workload=diagnosis.workload[:512],
            kind=change.type,
            problem=(diagnosis.problem or "")[:64],
            summary=describe(change),
            mode=rule.mode,
            production=production,
            created_at=now,
            change=frozen(change),
        )
        if await policy.tried(session, run, now):
            continue
        if why := await policy.elsewhere(session, cluster_id, change.target):
            logger.info("Automatic fixes: {} is left alone: {}", run.workload, why)
            continue
        if why := await _strangers(registry, cluster_id, change, diagnosis.affected):
            # Nothing is stored and nobody is told: the next scan asks again.
            logger.info("Automatic fixes: {} is left alone: {}", run.workload, why)
            continue
        if why := await policy.ceiling(session, cluster_id, run.workload, change):
            await end(session, _add(session, run), "refused", why)
            continue
        if production and not rule.production:
            await end(
                session,
                _add(session, run),
                "refused",
                "It is a production cluster, and automatic fixes are not turned on for "
                f"production in project {rule.project}",
            )
            continue
        if not await policy.room(session, cluster_id, now):
            logger.info("Automatic fixes: the hourly limit is reached, {} waits", run.workload)
            continue
        run.status = "pending" if rule.mode == "approval" else "running"
        run.heartbeat_at = datetime.now(UTC)
        _add(session, run)
        await session.commit()
        if run.status == "running":
            start.append(run.id)
            continue
        await _say(session, run, "Asks to fix", f"{run.summary}. Waiting for an editor to approve")
    return start


def _add(session: AsyncSession, run: AutofixRun) -> AutofixRun:
    session.add(run)
    return run


async def expire(session: AsyncSession, now: datetime) -> None:
    """Requests nobody answered in time. Ended runs older than ``KEEP`` go: Activity has them.
    Memory fixes stay: the first one of a container is what ``policy.ceiling`` measures from."""
    await session.execute(
        delete(AutofixRun).where(
            AutofixRun.org_id == DEFAULT_ORG,
            AutofixRun.finished_at.is_not(None),
            AutofixRun.kind != "resource",
            AutofixRun.created_at < now - KEEP,
        )
    )
    await session.commit()
    wait = timedelta(minutes=(await policy.load(session)).approval_minutes)
    rows = await session.scalars(
        select(AutofixRun).where(
            AutofixRun.org_id == DEFAULT_ORG,
            AutofixRun.status == "pending",
            AutofixRun.created_at < now - wait,
        )
    )
    for run in rows.all():
        if await claim(session, run, "pending", "expired"):
            await end(session, run, "expired", "Nobody answered in time", announce=False)


async def reject_waiting(session: AsyncSession, by: str) -> int:
    """The switch was turned off: nothing that waits may run later."""
    rows = await session.scalars(
        select(AutofixRun).where(AutofixRun.org_id == DEFAULT_ORG, AutofixRun.status == "pending")
    )
    count = 0
    for run in rows.all():
        if await claim(session, run, "pending", "rejected"):
            run.decided_by, run.decided_at = by, datetime.now(UTC)
            await end(session, run, "rejected", "Automatic fixes were turned off", announce=False)
            count += 1
    return count


async def claim(session: AsyncSession, run: AutofixRun, old: str, new: str) -> bool:
    """Move a run on if nobody else did. Decided by the database, like a fix's own state."""
    moved = await session.execute(
        update(AutofixRun)
        .where(AutofixRun.id == run.id, AutofixRun.status == old)
        .values(status=new)
    )
    await session.commit()
    if int(getattr(moved, "rowcount", 0) or 0) != 1:
        return False
    await session.refresh(run)
    return True


async def get(session: AsyncSession, run_id: str) -> AutofixRun | None:
    query = select(AutofixRun).where(AutofixRun.id == run_id, AutofixRun.org_id == DEFAULT_ORG)
    return (await session.execute(query)).scalar_one_or_none()


# --- One run -----------------------------------------------------------------------------------


async def execute(registry: ClusterRegistry, run_id: str) -> None:
    """Review, apply, check, and keep or put back. The run must be ``running``."""
    async with get_sessionmaker()() as session:
        run = await get(session, run_id)
        if run is None or run.status != "running":
            return
        async with _alive(run.id):
            await _execute(session, registry, run)


@contextlib.asynccontextmanager
async def _alive(run_id: str) -> AsyncIterator[None]:
    """Say that a run is being worked on, every BEAT, for as long as it is."""
    task = asyncio.create_task(_beat(run_id), name=f"autofix-beat-{run_id}")
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def _beat(run_id: str) -> None:
    while True:
        await asyncio.sleep(BEAT.total_seconds())
        try:
            async with get_sessionmaker()() as session:
                await session.execute(
                    update(AutofixRun)
                    .where(AutofixRun.id == run_id, AutofixRun.status.in_(("running", "applied")))
                    .values(heartbeat_at=datetime.now(UTC))
                )
                await session.commit()
        except Exception as exc:  # the next beat tries again
            logger.warning("Automatic fixes: run {} could not say it is alive: {}", run_id, exc)


async def _execute(session: AsyncSession, registry: ClusterRegistry, run: AutofixRun) -> None:
    try:
        fix, confirm = await _apply(session, registry, run)
    except Stop as stop:
        # "retry" is not a try: it is recorded, and the next scan may start again.
        await end(session, run, stop.status, str(stop), announce=stop.status != "retry")
        return
    except Exception as exc:
        # Something outside the cluster failed. If the change was made anyway it must still be
        # checked, never left alone.
        made = await fixes.get(session, run.fix_id) if run.fix_id else None
        if made is None or made.status != "applied":
            await end(session, run, "refused", describe_error(exc))
            return
        fix, confirm = made, await production_name(session, registry, run.cluster_id)
    try:
        await _conclude(session, registry, run, fix, confirm)
    except Exception as exc:
        # Applied and not checked is the one state nobody may be left in.
        await session.rollback()
        await end(
            session,
            run,
            "stuck",
            f"The fix was applied and could not be checked: {describe_error(exc)}. Look at it now",
        )


async def _apply(
    session: AsyncSession, registry: ClusterRegistry, run: AutofixRun
) -> tuple[Fix, str | None]:
    if not await policy.is_on(session):
        raise Stop("refused", "Automatic fixes were turned off before it started")
    rule = await policy.rule_for(session, run.cluster_id, run.namespace, run.kind)
    if rule is None:
        raise Stop("refused", "This kind of fix is no longer allowed here")
    paused = (await policy.load(session)).paused
    if run.project_id in paused or rule.project_id in paused:
        raise Stop("refused", "Automatic fixes are paused for this project")
    name = await production_name(session, registry, run.cluster_id)
    if name and not rule.production:
        raise Stop("refused", "It is a production cluster, and that is not turned on here")
    api = registry.api_client(run.cluster_id)

    # Look again, with the rules only: the fix is planned from what is true now, and the proof is
    # kept as an investigation of its own.
    settings = (await effective_settings(session, get_settings())).model_copy(
        update={"registry_lookup": False}
    )
    scope = Scope(cluster_id=run.cluster_id, namespace=run.namespace)
    report = await asyncio.wait_for(diagnose(api, scope, settings, None), SCAN_TIMEOUT)
    diagnosis = next(
        (
            d
            for d in report.diagnoses
            if d.workload == run.workload
            and d.problem == run.problem
            and (change := eligible(d)) is not None
            and change.type == run.kind
        ),
        None,
    )
    if diagnosis is None or diagnosis.change is None:
        raise Stop("gone", "The problem was no longer there when KubeiQ looked again")
    change = diagnosis.change
    if run.change is None or frozen(change) != run.change:
        # The rules propose something else now than what was stored, and maybe approved. That
        # other change had no yes: it is a new problem for the next scan.
        raise Stop(
            "gone",
            "The fix the rules propose now is not the one this request was for"
            f" ({describe(change)}). Nothing was changed",
        )
    investigation = await investigations.create(
        session, run.cluster_id, run.namespace, origin=f"{ACTION}:{run.id}"
    )
    await investigations.mark_completed(session, investigation, report)
    run.investigation_id = investigation.id
    await session.commit()

    caller = fixes.Caller(session, registry, actor(run.cluster_id, run.namespace))
    for _ in range(APPLY_TRIES):
        fix = await _reviewed(session, api, caller, run, investigation, diagnosis)
        if fix is None:
            continue  # the object moved between the check and the review: check it again
        if not await policy.is_on(session):  # the kill switch, a moment before the write
            raise Stop("refused", "Automatic fixes were turned off before it was applied")
        # This run is stored as "running" by now. The others store that they start before they ask
        # about runs, so of two that start together at least one sees the other.
        if why := await policy.elsewhere(session, run.cluster_id, change.target):
            raise Stop("retry", f"{why}. Nothing was changed, and KubeiQ looks again later")
        try:
            fix = await fixes.apply(caller, fix, name)
        except HTTPException as exc:
            await session.refresh(fix)
            if fix.status == "unknown":
                raise Stop("stuck", str(exc.detail)) from None
            if exc.status_code == 409:
                continue  # it moved between the review and the write: nothing was changed
            raise Stop("refused", str(exc.detail)) from None
        run.status, run.heartbeat_at = "applied", datetime.now(UTC)
        await session.commit()
        await _say(session, run, "Applied a fix", f"{run.summary}. Checking whether it worked")
        return fix, name
    raise Stop(
        "retry",
        f"The object kept changing while KubeiQ was checking it ({APPLY_TRIES} tries). Nothing "
        "was changed. KubeiQ looks again at the next scan",
    )


async def _reviewed(
    session: AsyncSession,
    api: ApiClient,
    caller: fixes.Caller,
    run: AutofixRun,
    investigation: Investigation,
    diagnosis: Diagnosis,
) -> Fix | None:
    """Check the live object and review the fix on it. None when the object moved in between:
    the patch is bound to the version the review read, which must be the one that was checked."""
    change = diagnosis.change
    if change is None:
        raise Stop("gone", "The problem has no fix any more")
    try:
        obj = await asyncio.to_thread(live.get, api, plan.path_of(change.target))
    except (ApiException, InvalidPathError) as exc:
        raise Stop("refused", f"The object could not be read: {describe_error(exc)}") from None
    read = _reader(api, run.namespace)
    if why := await asyncio.to_thread(blast.check, change, obj, read):
        if live.managed_by(obj) and (sent := await delivery.propose(run, diagnosis)):
            why = f"{why}. {sent}"
        raise Stop("refused", why)
    if change.target.kind in WORKLOADS and (
        why := await asyncio.to_thread(
            blast.owned, change.target.kind, obj, diagnosis.affected, read
        )
    ):
        raise Stop("refused", why)
    if why := await policy.ceiling(session, run.cluster_id, run.workload, change):
        raise Stop("refused", why)
    try:
        review = await fixes.review(caller, investigation, diagnosis, None)
    except HTTPException as exc:
        if exc.status_code == 409:
            return None
        raise Stop("refused", str(exc.detail)) from None
    fix = await fixes.get(session, review.id)
    if fix is None:
        raise Stop("refused", "The review was lost")
    run.fix_id = fix.id
    await session.commit()
    bound = fixes.load(fix)
    checked = obj.get("metadata") or {}
    if bound is None or bound.uid != checked.get("uid"):
        raise Stop("refused", "The object was replaced while KubeiQ was checking it")
    return fix if bound.version == checked.get("resourceVersion") else None


def _reader(api: ApiClient, namespace: str) -> blast.Reader:
    def read(
        kind: str, name: str | None, selector: dict[str, str] | None
    ) -> list[dict[str, Any]] | None:
        try:
            group, version, resource = _READS[kind]
            path = resource_path(group, version, resource, namespace, name)
            if name:
                return [live.get(api, path, [])]
            query: list[tuple[str, Any]] = [("limit", str(LIST_LIMIT))]
            if selector:
                query.append(("labelSelector", ",".join(f"{k}={v}" for k, v in selector.items())))
            items: list[dict[str, Any]] = []
            token = ""
            for _ in range(LIST_PAGES):
                page = live.get(api, path, [*query, ("continue", token)] if token else query)
                items += page.get("items") or []
                token = (page.get("metadata") or {}).get("continue") or ""
                if not token:
                    return items
            return None  # more than was read: not enough to say "none"
        except ApiException as exc:
            return [] if name and exc.status == 404 else None
        except Exception:
            return None

    return read


async def _conclude(
    session: AsyncSession,
    registry: ClusterRegistry,
    run: AutofixRun,
    fix: Fix,
    confirm: str | None,
) -> None:
    """Ask the rules whether it worked, and put the change back unless they say yes."""
    await checker.run(fix.id, registry)
    await session.refresh(fix)
    await session.refresh(run)
    if run.status not in ("running", "applied"):
        return  # another copy of KubeiQ took this run over and ended it: its word stands
    if fix.status == "undoing":  # someone is putting it back right now
        if await _undone_elsewhere(session, run, fix, "It was undone while KubeiQ was checking"):
            return
        if fix.status == "undoing":
            await end(
                session, run, "stuck", "Someone else's undo of this fix did not finish. Look at it"
            )
            return
    if fix.status != "applied":  # a person undid it meanwhile
        who = f" by {fix.undone_by}" if fix.undone_by else ""
        await end(session, run, "reverted", f"It was undone{who} while KubeiQ was checking")
        return
    if fix.verdict == "fixed":
        await end(session, run, "fixed", "The rules confirm that it worked")
        return
    why = _NOT_KEPT.get(fix.verdict or "unknown", _NOT_KEPT["unknown"])
    if fix.verdict_detail:
        why = f"{why}: {clean(fix.verdict_detail, 240)}"
    caller = fixes.Caller(session, registry, actor(run.cluster_id, run.namespace))
    try:
        await fixes.undo(caller, fix, confirm)
    except HTTPException as exc:
        if await _undone_elsewhere(session, run, fix, why):
            return
        await end(
            session, run, "stuck", f"{why}. It could not be put back: {exc.detail}. Look at it now"
        )
        return
    await end(session, run, "reverted", f"{why}. The previous values are back")


async def _undone_elsewhere(session: AsyncSession, run: AutofixRun, fix: Fix, why: str) -> bool:
    """Whether an undo that was refused here is in someone else's hands: a person, or another copy
    of KubeiQ that took this run over. Then nothing failed, and nothing is "stuck": the one who
    has it says how it ended."""
    for _ in range(UNDO_WAIT):
        await session.refresh(fix)
        await session.refresh(run)
        if run.status not in ("running", "applied"):
            return True  # the other copy of KubeiQ finished the run
        if fix.status == "undone":
            who = f" by {fix.undone_by}" if fix.undone_by else ""
            await end(session, run, "reverted", f"{why}. It was put back{who}")
            return True
        if fix.status != "undoing":
            return False
        await asyncio.sleep(1)
    return False


async def interrupted(session: AsyncSession) -> bool:
    """Whether a restart cut a run short, so that ``resume`` has work."""
    found = await session.scalar(
        select(AutofixRun.id)
        .where(AutofixRun.org_id == DEFAULT_ORG, AutofixRun.status.in_(("running", "applied")))
        .limit(1)
    )
    return found is not None


async def resume(registry: ClusterRegistry, stale: timedelta = STALE) -> None:
    """After a start: runs that were cut short. What was applied and never checked is put back.

    Only a run that has been silent for ``stale`` is taken, and only by one process: another copy
    of KubeiQ may be in the middle of it. Younger ones are looked at again when they are due."""
    for _ in range(4):
        async with get_sessionmaker()() as session:
            rows = await session.scalars(
                select(AutofixRun).where(
                    AutofixRun.org_id == DEFAULT_ORG, AutofixRun.status.in_(("running", "applied"))
                )
            )
            waits: list[timedelta] = []
            for run in rows.all():
                now = datetime.now(UTC)
                seen = run.heartbeat_at
                if seen is not None and seen.tzinfo is None:
                    seen = seen.replace(tzinfo=UTC)
                if seen is not None and now - seen < stale:
                    waits.append(stale - (now - seen))
                    continue
                if await _take_over(session, run):
                    await _resume_one(session, registry, run)
        if not waits:
            return
        await asyncio.sleep(max(w.total_seconds() for w in waits) + 1)


async def _take_over(session: AsyncSession, run: AutofixRun) -> bool:
    """Claim a silent run, decided by the database: two processes never both get it."""
    silent = (
        AutofixRun.heartbeat_at.is_(None)
        if run.heartbeat_at is None
        else or_(AutofixRun.heartbeat_at == run.heartbeat_at, AutofixRun.heartbeat_at.is_(None))
    )
    moved = await session.execute(
        update(AutofixRun)
        .where(AutofixRun.id == run.id, AutofixRun.status == run.status, silent)
        .values(heartbeat_at=datetime.now(UTC))
    )
    await session.commit()
    if int(getattr(moved, "rowcount", 0) or 0) != 1:
        return False
    await session.refresh(run)
    return True


async def _resume_one(session: AsyncSession, registry: ClusterRegistry, run: AutofixRun) -> None:
    fix = await fixes.get(session, run.fix_id) if run.fix_id else None
    if fix is None or fix.status in ("review", "failed"):
        await end(session, run, "refused", "KubeiQ restarted before it was applied")
    elif fix.status == "applied":
        run.status = "applied"
        await session.commit()
        try:
            name = await production_name(session, registry, run.cluster_id)
            async with _alive(run.id):
                await _conclude(session, registry, run, fix, name)
        except Exception as exc:
            await session.rollback()
            await end(session, run, "stuck", f"Not checked: {describe_error(exc)}")
    else:
        await end(
            session,
            run,
            "stuck",
            "KubeiQ restarted before the cluster answered. The change may have been made",
        )


# --- The record --------------------------------------------------------------------------------

_TITLES = {
    "fixed": "Fixed",
    "reverted": "Put a fix back",
    "stuck": "Could not put a fix back",
    "refused": "Did not fix",
    "gone": "Did not fix",
    "retry": "Did not fix yet",
    "rejected": "Fix rejected",
    "expired": "Fix request expired",
}


async def end(
    session: AsyncSession, run: AutofixRun, status: str, detail: str, *, announce: bool = True
) -> None:
    """Every run ends here: stored, recorded, announced, and counted against the project."""
    now = datetime.now(UTC)
    if run not in session:
        session.add(run)
    run.status, run.detail, run.finished_at = status, detail[:2000], now
    await session.commit()
    if status in ("reverted", "stuck"):
        lately = await policy.put_back_lately(session, run.project_id, now)
        if status == "stuck" or lately >= policy.PAUSE_AFTER:
            why = (
                "A fix could not be put back"
                if status == "stuck"
                else f"{lately} automatic fixes were put back within a day"
            )
            await policy.pause(session, run.project_id, why)
            detail = f"{detail}. Automatic fixes are paused for this project until an admin resumes"
    if announce:
        await _say(session, run, _TITLES.get(status, "Automatic fix"), detail, ok=status == "fixed")
    else:
        await _record(session, run, f"{_TITLES.get(status, status)}: {detail}", ok=False)


async def _record(session: AsyncSession, run: AutofixRun, detail: str, ok: bool) -> None:
    await audit.record(
        session,
        run.decided_by if run.status == "rejected" and run.decided_by else ACTOR,
        ACTION,
        target=run.workload,
        cluster_id=run.cluster_id,
        namespace=run.namespace,
        detail=detail[:2000],
        ok=ok,
    )


async def _say(
    session: AsyncSession, run: AutofixRun, title: str, text: str, *, ok: bool = True
) -> None:
    """The activity log and the channels, for every step (ADR 0070, points 15 and 16)."""
    text = text.rstrip(".")
    approved = (
        f" Approved by {run.decided_by}." if run.decided_by and run.mode == "approval" else ""
    )
    await _record(session, run, f"{title}: {text}.{approved}", ok)
    name = run.workload.rsplit("/", 1)[-1]
    page = f"/doctor?id={run.investigation_id}" if run.investigation_id else "/settings#changes"
    alert = Alert(
        key=f"autofix.acted:{run.id}:{run.status}",
        rule="autofix.acted",
        cluster_id=run.cluster_id,
        cluster=None,
        title=f"KubeiQ automatic fix: {title.lower()} {name} in {run.namespace}",
        text=f"{run.problem}. {text}.{approved}",
        link=link(page),
        resolved=run.status == "fixed",
    )
    await outbox.put(session, alert)
    await session.commit()


class Runner:
    """Runs in the background, so a three-minute check never holds Watch up."""

    def __init__(self) -> None:
        self._tasks: set[asyncio.Task[None]] = set()

    def start(self, registry: ClusterRegistry, run_ids: list[str]) -> None:
        for run_id in run_ids:
            self._keep(asyncio.create_task(execute(registry, run_id), name=f"autofix-{run_id}"))

    def start_resume(self, registry: ClusterRegistry) -> None:
        self._keep(asyncio.create_task(resume(registry), name="autofix-resume"))

    def _keep(self, task: asyncio.Task[None]) -> None:
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def shutdown(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)


runner = Runner()
