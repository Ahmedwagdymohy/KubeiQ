"""Automatic fixes (ADR 0070): from what Watch found to a change that is kept or put back.

Nothing here writes to a cluster itself. A run is an Apply Fix (`fixes/service.py`), made by an
account that may fix in one namespace, behind the same gate as a person. This file decides whether
to start one, and what to do with the answer.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException
from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from loguru import logger
from sqlalchemy import select, update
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
from kubeiq.db.models import DEFAULT_ORG, AutofixRun, Fix
from kubeiq.db.session import get_sessionmaker
from kubeiq.detectors.changes import (
    Change,
    SetImage,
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
LIST_LIMIT = 200
_READS: dict[str, tuple[str, str, str]] = {
    **plan.PATHS,
    "Pod": ("", "v1", "pods"),
}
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
    return change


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
    if isinstance(change, SetImage):
        return (
            f"Use image {v(change.image)} for container {v(change.container)} (was {v(change.was)})"
        )
    return "A fix"


# --- From a Watch scan to a run ---------------------------------------------------------------


async def consider(report: DiagnosisReport, now: datetime | None = None) -> list[str]:
    """Look at one Watch scan of a cluster. Returns the runs to start now; those that wait for a
    person are stored and announced. Never raises: Watch goes on without it."""
    try:
        async with get_sessionmaker()() as session:
            return await _consider(session, report, now or datetime.now(UTC))
    except Exception as exc:
        logger.warning("Automatic fixes: {} was not looked at: {}", report.cluster_id, exc)
        return []


async def _consider(session: AsyncSession, report: DiagnosisReport, now: datetime) -> list[str]:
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
        )
        if await policy.tried(session, run, now):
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
    """Requests nobody answered in time."""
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
        try:
            fix, confirm = await _apply(session, registry, run)
        except Stop as stop:
            await end(session, run, stop.status, str(stop))
            return
        except Exception as exc:
            # Something outside the cluster failed. If the change was made anyway it must still be
            # checked, never left alone.
            made = await fixes.get(session, run.fix_id) if run.fix_id else None
            if made is None or made.status != "applied":
                await end(session, run, "refused", describe_error(exc))
                return
            fix, confirm = made, await production_name(session, registry, run.cluster_id)
        await _conclude(session, registry, run, fix, confirm)


async def _apply(
    session: AsyncSession, registry: ClusterRegistry, run: AutofixRun
) -> tuple[Fix, str | None]:
    if not await policy.is_on(session):
        raise Stop("refused", "Automatic fixes were turned off before it started")
    rule = await policy.rule_for(session, run.cluster_id, run.namespace, run.kind)
    if rule is None:
        raise Stop("refused", "This kind of fix is no longer allowed here")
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
    investigation = await investigations.create(
        session, run.cluster_id, run.namespace, origin=f"{ACTION}:{run.id}"
    )
    await investigations.mark_completed(session, investigation, report)
    run.investigation_id, run.summary = investigation.id, describe(change)
    await session.commit()

    try:
        obj = await asyncio.to_thread(live.get, api, plan.path_of(change.target))
    except (ApiException, InvalidPathError) as exc:
        raise Stop("refused", f"The object could not be read: {describe_error(exc)}") from None
    if why := blast.check(change, obj, _reader(api, run.namespace)):
        if live.managed_by(obj) and (sent := await delivery.propose(run, diagnosis)):
            why = f"{why}. {sent}"
        raise Stop("refused", why)

    caller = fixes.Caller(session, registry, actor(run.cluster_id, run.namespace))
    try:
        review = await fixes.review(caller, investigation, diagnosis, None)
    except HTTPException as exc:
        raise Stop("refused", str(exc.detail)) from None
    fix = await fixes.get(session, review.id)
    if fix is None:
        raise Stop("refused", "The review was lost")
    run.fix_id, run.summary = fix.id, fix.summary
    await session.commit()
    if not await policy.is_on(session):  # the kill switch, a moment before the write
        raise Stop("refused", "Automatic fixes were turned off before it was applied")
    try:
        fix = await fixes.apply(caller, fix, name)
    except HTTPException as exc:
        await session.refresh(fix)
        if fix.status == "unknown":
            raise Stop("stuck", str(exc.detail)) from None
        raise Stop("refused", str(exc.detail)) from None
    run.status = "applied"
    await session.commit()
    await _say(session, run, "Applied a fix", f"{run.summary}. Checking whether it worked")
    return fix, name


def _reader(api: ApiClient, namespace: str) -> blast.Reader:
    def read(
        kind: str, name: str | None, selector: dict[str, str] | None
    ) -> list[dict[str, Any]] | None:
        try:
            group, version, resource = _READS[kind]
            path = resource_path(group, version, resource, namespace, name)
            query: list[tuple[str, Any]] = [] if name else [("limit", str(LIST_LIMIT))]
            if selector:
                query.append(("labelSelector", ",".join(f"{k}={v}" for k, v in selector.items())))
            found = live.get(api, path, query)
        except ApiException as exc:
            return [] if name and exc.status == 404 else None
        except Exception:
            return None
        if name:
            return [found]
        if found.get("metadata", {}).get("continue"):
            return None  # more than was read: not enough to say "none"
        return list(found.get("items") or [])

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
        await end(
            session, run, "stuck", f"{why}. It could not be put back: {exc.detail}. Look at it now"
        )
        return
    await end(session, run, "reverted", f"{why}. The previous values are back")


async def interrupted(session: AsyncSession) -> bool:
    """Whether a restart cut a run short, so that ``resume`` has work."""
    found = await session.scalar(
        select(AutofixRun.id)
        .where(AutofixRun.org_id == DEFAULT_ORG, AutofixRun.status.in_(("running", "applied")))
        .limit(1)
    )
    return found is not None


async def resume(registry: ClusterRegistry) -> None:
    """At startup: a restart cut these short. What was applied and never checked is put back."""
    async with get_sessionmaker()() as session:
        rows = await session.scalars(
            select(AutofixRun).where(
                AutofixRun.org_id == DEFAULT_ORG, AutofixRun.status.in_(("running", "applied"))
            )
        )
        for run in rows.all():
            fix = await fixes.get(session, run.fix_id) if run.fix_id else None
            if fix is None or fix.status in ("review", "failed"):
                await end(session, run, "refused", "KubeiQ restarted before it was applied")
            elif fix.status == "applied":
                run.status = "applied"
                await session.commit()
                try:
                    name = await production_name(session, registry, run.cluster_id)
                    await _conclude(session, registry, run, fix, name)
                except Exception as exc:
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
