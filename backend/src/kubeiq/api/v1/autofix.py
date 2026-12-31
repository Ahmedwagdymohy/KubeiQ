"""Automatic fixes (ADR 0070): the switches for admins, and the fixes that wait for an answer."""

from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository as audit
from kubeiq.auth.deps import AdminUser, CurrentUser, SignedInUser
from kubeiq.autofix import approvals, engine, policy
from kubeiq.autofix.models import (
    ALLOWED,
    AutofixOut,
    AutofixSettings,
    DecisionIn,
    KindOut,
    PolicyIn,
    PolicyOut,
    ProjectPolicies,
    RunOut,
    SettingsIn,
)
from kubeiq.clusters.registry import ClusterRegistry, get_registry
from kubeiq.core.config import get_settings
from kubeiq.db.models import DEFAULT_ORG, Project
from kubeiq.db.session import get_session
from kubeiq.settings.service import changes_enabled
from kubeiq.watch import service as watch

router = APIRouter(prefix="/autofix", tags=["autofix"])
Session = Annotated[AsyncSession, Depends(get_session)]
Registry = Annotated[ClusterRegistry, Depends(get_registry)]


async def _out(session: AsyncSession) -> AutofixOut:
    saved = await policy.load(session)
    by_project: dict[str, list[PolicyOut]] = {}
    for row in await policy.policies(session):
        if row.kind in ALLOWED:
            by_project.setdefault(row.project_id, []).append(PolicyOut.model_validate(row))
    projects = await audit.list_projects(session)
    return AutofixOut(
        enabled=saved.enabled,
        allowed=policy.allowed(),
        changes_enabled=await changes_enabled(session),
        watch_enabled=get_settings().watch and (await watch.load(session)).enabled,
        per_cluster_per_hour=saved.per_cluster_per_hour,
        per_hour=saved.per_hour,
        approval_minutes=saved.approval_minutes,
        memory_times=saved.memory_times,
        memory_max_mi=saved.memory_max_mi,
        kinds=[KindOut(id=k, name=name, when=when) for k, (name, when) in ALLOWED.items()],
        projects=[
            ProjectPolicies(
                project_id=p.id,
                project=p.name,
                paused=saved.paused.get(p.id),
                policies=by_project.get(p.id, []),
            )
            for p in projects
        ],
        counts=await policy.counts(session, datetime.now(UTC)),
    )


@router.get("", response_model=AutofixOut)
async def get_autofix(session: Session, _: AdminUser) -> AutofixOut:
    return await _out(session)


@router.put("", response_model=AutofixOut)
async def put_autofix(body: SettingsIn, session: Session, admin: AdminUser) -> AutofixOut:
    """The switch and the limits. Turning it off also rejects everything that waits."""
    if body.enabled and not policy.allowed():
        raise HTTPException(
            status_code=409, detail="Automatic fixes are forbidden by KUBEIQ_AUTOFIX=false"
        )
    saved = await policy.load(session)
    was = saved.enabled
    await policy.save(session, AutofixSettings(**body.model_dump(), paused=saved.paused))
    detail = (
        f"{'on' if body.enabled else 'off'}, at most {body.per_cluster_per_hour} per cluster and "
        f"{body.per_hour} in all per hour, requests wait {body.approval_minutes} min, memory "
        f"limits up to {body.memory_times} times the first and {body.memory_max_mi}Mi"
    )
    await audit.record(session, admin.username, "settings.autofix", detail=detail)
    if was and not body.enabled:
        await engine.reject_waiting(session, admin.username)
    return await _out(session)


@router.put("/projects/{project_id}", response_model=AutofixOut)
async def put_project(
    project_id: str, body: list[PolicyIn], session: Session, admin: AdminUser
) -> AutofixOut:
    """The kinds of fix that may run on their own in one project. An empty list: none."""
    project = await session.get(Project, project_id)
    if project is None or project.org_id != DEFAULT_ORG:
        raise HTTPException(status_code=404, detail="Project not found")
    if len({p.kind for p in body}) != len(body):
        raise HTTPException(status_code=422, detail="Each kind of fix can be listed once")
    said = await policy.set_policies(session, project_id, body, admin.username)
    if said:
        await audit.record(
            session,
            admin.username,
            "settings.autofix",
            target=f"project/{project.name}",
            detail="; ".join(said),
        )
    return await _out(session)


@router.post("/projects/{project_id}/resume", response_model=AutofixOut)
async def resume_project(project_id: str, session: Session, admin: AdminUser) -> AutofixOut:
    """After KubeiQ stopped fixing in a project on its own (ADR 0070, point 13)."""
    project = await session.get(Project, project_id)
    if project is None or project.org_id != DEFAULT_ORG:
        raise HTTPException(status_code=404, detail="Project not found")
    if await policy.resume(session, project_id):
        await audit.record(
            session,
            admin.username,
            "settings.autofix",
            target=f"project/{project.name}",
            detail="Resumed after KubeiQ paused it",
        )
    return await _out(session)


@router.get("/runs", response_model=list[RunOut])
async def list_runs(
    session: Session,
    registry: Registry,
    user: CurrentUser,
    status: Annotated[Literal["pending"] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[RunOut]:
    """What KubeiQ did on its own or asks to do, within the caller's namespaces."""
    if status == "pending":
        return await approvals.pending(session, registry, user)
    return await approvals.recent(session, registry, user, limit)


@router.post("/runs/{run_id}/decision", response_model=RunOut)
async def decide(
    run_id: str, body: DecisionIn, session: Session, registry: Registry, user: SignedInUser
) -> RunOut:
    """Approve or reject a fix that waits. Not ``@reads``: an API token can never approve."""
    run = await approvals.decide(session, registry, run_id, user, body.approve, body.confirm)
    if run.status == "running":
        engine.runner.start(registry, [run.id])
    return await approvals.to_out(session, registry, user, run)
