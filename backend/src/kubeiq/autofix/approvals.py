"""Fixes that wait for a person: the one place they are listed and decided (ADR 0070, point 19).

The app's routes call these two functions, and so does anything else that lets a person answer,
such as a chat integration. Such a caller maps its own identity to a KubeiQ user first and passes
that user's ``Principal`` (``auth.deps.principal_for``): the decision is checked and recorded as
theirs. Nothing here takes a change from the caller, only which run, and yes or no.

    waiting = await approvals.pending(session, registry, principal)
    run = await approvals.decide(session, registry, run_id, principal, approve=True, confirm=None)
    if run.status == "running":
        engine.runner.start(registry, [run.id])   # or await engine.execute(registry, run.id)
"""

from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository as audit
from kubeiq.auth.changes import allow_change, production_name
from kubeiq.auth.deps import Principal
from kubeiq.autofix import engine, policy
from kubeiq.autofix.models import RunOut
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.db.models import DEFAULT_ORG, AutofixRun

APPROVE = "autofix.approve"
REJECT = "autofix.reject"


def may_see(user: Principal, run: AutofixRun) -> bool:
    return user.access.can("investigate", run.cluster_id, run.namespace)


def may_decide(user: Principal, run: AutofixRun) -> bool:
    return user.token is None and user.access.can("fix", run.cluster_id, run.namespace)


async def to_out(
    session: AsyncSession, registry: ClusterRegistry, user: Principal, run: AutofixRun
) -> RunOut:
    out = RunOut.model_validate(run)
    if run.status == "pending":
        wait = timedelta(minutes=(await policy.load(session)).approval_minutes)
        out.expires_at = run.created_at + wait
        out.can_decide = may_decide(user, run)
        out.confirm_name = await production_name(session, registry, run.cluster_id)
    return out


async def pending(
    session: AsyncSession, registry: ClusterRegistry, user: Principal
) -> list[RunOut]:
    """What waits for an answer, oldest first, within what this person may see."""
    await engine.expire(session, datetime.now(UTC))
    rows = await session.scalars(
        select(AutofixRun)
        .where(AutofixRun.org_id == DEFAULT_ORG, AutofixRun.status == "pending")
        .order_by(AutofixRun.created_at)
        .limit(100)
    )
    return [await to_out(session, registry, user, r) for r in rows.all() if may_see(user, r)]


async def recent(
    session: AsyncSession, registry: ClusterRegistry, user: Principal, limit: int = 50
) -> list[RunOut]:
    rows = await session.scalars(
        select(AutofixRun)
        .where(AutofixRun.org_id == DEFAULT_ORG)
        .order_by(AutofixRun.created_at.desc())
        .limit(500)
    )
    seen = [r for r in rows.all() if may_see(user, r)][:limit]
    return [await to_out(session, registry, user, r) for r in seen]


async def decide(
    session: AsyncSession,
    registry: ClusterRegistry,
    run_id: str,
    approver: Principal,
    approve: bool,
    confirm: str | None = None,
) -> AutofixRun:
    """Approve or reject a waiting fix as ``approver``. An approved run comes back ``running``:
    the caller starts it (``engine.runner.start``). Raises ``HTTPException`` like a route would."""
    run = await engine.get(session, run_id)
    if run is None or not may_see(approver, run):
        raise HTTPException(status_code=404, detail="Request not found")
    action = APPROVE if approve else REJECT
    if approver.token is not None:
        raise HTTPException(status_code=403, detail="API tokens cannot answer this. Sign in")
    # ADR 0009's gate, as this person: the switch, their access here, and on production the name.
    await allow_change(
        session,
        registry,
        approver,
        run.cluster_id,
        run.namespace,
        confirm,
        action,
        run.workload,
        permission="fix",
        ask_name=approve,
    )
    await engine.expire(session, datetime.now(UTC))
    await session.refresh(run)
    if approve and not await policy.is_on(session):
        raise HTTPException(status_code=409, detail="Automatic fixes are turned off")
    if approve and run.project_id in (await policy.load(session)).paused:
        raise HTTPException(
            status_code=409,
            detail="Automatic fixes are paused for this project. An admin resumes them in Settings",
        )
    if run.status != "pending" or not await engine.claim(
        session, run, "pending", "running" if approve else "rejected"
    ):
        raise HTTPException(status_code=409, detail=f"This request is already {run.status}")
    run.decided_by, run.decided_at = approver.username, datetime.now(UTC)
    run.heartbeat_at = run.decided_at
    await session.commit()
    if approve:
        await audit.record(
            session,
            approver.username,
            action,
            target=run.workload,
            cluster_id=run.cluster_id,
            namespace=run.namespace,
            detail=f"Approved: {run.summary}",
        )
    else:
        await engine.end(session, run, "rejected", f"Rejected by {approver.username}")
    return run
