"""Apply Fix (ADR 0023): review a diagnosis' fix, apply it, see whether it worked, undo it.

None of these is ``@reads``: a personal API token, and so an MCP client, can never apply.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth.changes import production_name
from kubeiq.auth.deps import CurrentUser, Principal, SignedInUser
from kubeiq.clusters.registry import ClusterRegistry, get_registry
from kubeiq.db.models import Fix
from kubeiq.db.session import get_session
from kubeiq.fixes import plan, service
from kubeiq.fixes.models import ConfirmIn, FixOut, Offer, Review, ReviewIn
from kubeiq.fixes.verify import checker
from kubeiq.investigations import repository
from kubeiq.investigations.reading import find_diagnosis, readable

router = APIRouter(tags=["fixes"])

Session = Annotated[AsyncSession, Depends(get_session)]
Registry = Annotated[ClusterRegistry, Depends(get_registry)]


async def _fix(
    session: AsyncSession, user: Principal, fix_id: str, action: str | None = None
) -> Fix:
    """``action``: what the caller wants to do to it, so that a refusal is on record. Someone
    who may not see the fix still gets the answer a made-up id gets."""
    fix = await service.get(session, fix_id)
    if fix is None or not user.access.can("investigate", fix.cluster_id, fix.namespace):
        if fix is not None and action:
            await service.hidden(session, user, action, fix.cluster_id, fix.namespace, fix.target)
        raise HTTPException(status_code=404, detail="Fix not found")
    return fix


@router.get("/investigations/{investigation_id}/fixes", response_model=Offer)
async def offer(
    investigation_id: str,
    incident_id: str,
    session: Session,
    registry: Registry,
    user: CurrentUser,
) -> Offer:
    """What KubeiQ can do about one incident, and what was done about it already."""
    investigation = await readable(session, user, investigation_id)
    change = find_diagnosis(investigation, incident_id).change
    fixes = await service.of_incident(session, investigation_id, incident_id)
    return Offer(
        available=change is not None,
        ask=plan.ask(change) if change else None,
        # Also when only an applied proposal is listed: its undo asks for the same name.
        confirm_name=await production_name(session, registry, investigation.cluster_id)
        if change or fixes
        else None,
        fixes=[
            service.to_out(f)
            for f in fixes
            if user.access.can("investigate", f.cluster_id, f.namespace)
        ],
    )


@router.post("/investigations/{investigation_id}/fixes", response_model=Review)
async def review(
    investigation_id: str,
    body: ReviewIn,
    session: Session,
    registry: Registry,
    user: SignedInUser,
) -> Review:
    """The exact change, tried by the API server (a dry run). Nothing changes yet."""
    try:
        investigation = await readable(session, user, investigation_id)
    except HTTPException:
        hidden = await repository.get(session, investigation_id)
        if hidden is not None:
            await service.hidden(
                session, user, service.APPLY, hidden.cluster_id, hidden.namespace, None
            )
        raise
    diagnosis = find_diagnosis(investigation, body.incident_id)
    value = body.value.get_secret_value() if body.value else None
    return await service.review(
        service.Caller(session, registry, user), investigation, diagnosis, value
    )


@router.get("/fixes/{fix_id}", response_model=FixOut)
async def get_fix(fix_id: str, session: Session, user: CurrentUser) -> FixOut:
    return service.to_out(await _fix(session, user, fix_id))


@router.post("/fixes/{fix_id}/apply", response_model=FixOut)
async def apply(
    fix_id: str, body: ConfirmIn, session: Session, registry: Registry, user: SignedInUser
) -> FixOut:
    """Apply what was reviewed, then check in the background whether it worked."""
    fix = await _fix(session, user, fix_id, service.APPLY)
    fix = await service.apply(service.Caller(session, registry, user), fix, body.confirm)
    checker.start(fix.id, registry)
    return service.to_out(fix)


@router.post("/fixes/{fix_id}/undo", response_model=FixOut)
async def undo(
    fix_id: str, body: ConfirmIn, session: Session, registry: Registry, user: SignedInUser
) -> FixOut:
    fix = await _fix(session, user, fix_id, service.UNDO)
    return service.to_out(
        await service.undo(service.Caller(session, registry, user), fix, body.confirm)
    )


@router.post("/fixes/{fix_id}/check", response_model=FixOut)
async def check_again(
    fix_id: str, session: Session, registry: Registry, user: SignedInUser
) -> FixOut:
    """Look again. Only reads the cluster, so anyone who may see the fix may ask."""
    fix = await _fix(session, user, fix_id)
    fix = await service.settle(service.Caller(session, registry, user), fix)
    if await service.start_check(session, fix):
        checker.start(fix.id, registry)
    return service.to_out(fix)
