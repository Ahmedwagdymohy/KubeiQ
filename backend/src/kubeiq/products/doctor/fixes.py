"""Apply Fix (ADR 0023): review a diagnosis' fix, apply it, see whether it worked, undo it.

None of these is ``@reads``: a personal API token, and so an MCP client, can never apply.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.agent.diagnosis import Diagnosis
from kubeiq.auth import repository as audit
from kubeiq.auth.changes import production_name
from kubeiq.auth.deps import (
    CurrentUser,
    LoginThrottle,
    Principal,
    SignedInUser,
    check,
    org_of,
)
from kubeiq.clusters.registry import ClusterRegistry, get_registry
from kubeiq.db.models import Fix, Investigation
from kubeiq.db.session import get_session
from kubeiq.fixes import plan, pulls, service
from kubeiq.fixes.models import (
    ConfirmIn,
    FixOut,
    Offer,
    PulledOut,
    PullIn,
    PullOffer,
    Review,
    ReviewIn,
)
from kubeiq.fixes.verify import checker
from kubeiq.git import connections, repos
from kubeiq.investigations import repository
from kubeiq.investigations.reading import find_diagnosis, readable

router = APIRouter(tags=["fixes"])

Session = Annotated[AsyncSession, Depends(get_session)]
Registry = Annotated[ClusterRegistry, Depends(get_registry)]
# Previews and openings of pull requests one person may ask for: each reads a repository.
_pull_asks = LoginThrottle(limit=30, window=300)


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


# --- Fix as a pull request (ADR 0051) ---------------------------------------------------------


async def _pull_request(
    session: AsyncSession, user: Principal, investigation_id: str, body: ReviewIn
) -> tuple[Investigation, Diagnosis, pulls.Request]:
    """Who may ask: someone who can read the investigation and has ``fix`` on the workload's
    namespace. A refusal is recorded, like a refused cluster change."""
    investigation = await readable(session, user, investigation_id)
    diagnosis = find_diagnosis(investigation, body.incident_id)
    change = diagnosis.change
    if change is None:
        raise HTTPException(status_code=422, detail="KubeiQ cannot write this fix itself")
    target = change.target
    try:
        check(user, "fix", investigation.cluster_id, target.namespace)
        if investigation.namespace and investigation.namespace != target.namespace:
            raise HTTPException(
                status_code=422, detail="This fix is outside the investigated namespace"
            )
    except HTTPException as exc:
        await audit.record(
            session,
            user.username,
            pulls.ACTION,
            target=f"{target.kind}/{target.name}",
            cluster_id=investigation.cluster_id,
            namespace=target.namespace,
            detail=f"Refused: {exc.detail}",
            ok=False,
        )
        raise
    if not _pull_asks.allow(user.user_id or user.username):
        raise HTTPException(status_code=429, detail="That was many in a row. Wait a few minutes")
    return (
        investigation,
        diagnosis,
        pulls.Request(
            cluster_id=investigation.cluster_id,
            change=change,
            value=body.value.get_secret_value() if body.value else None,
            title=f"{diagnosis.workload}: {diagnosis.title}",
            why=diagnosis.root_cause,
            evidence=diagnosis.evidence,
            actor=user.username,
            user_id=user.user_id,
            investigation_id=investigation.id,
            incident_id=diagnosis.incident_id,
            org_id=org_of(user),
        ),
    )


@router.get("/investigations/{investigation_id}/pull-requests", response_model=PullOffer)
async def pull_offer(
    investigation_id: str, incident_id: str, session: Session, user: CurrentUser
) -> PullOffer:
    """Whether the fix of an incident can go to Git as a pull request, and the ones opened."""
    investigation = await readable(session, user, investigation_id)
    diagnosis = find_diagnosis(investigation, incident_id)
    change, owner = diagnosis.change, diagnosis.managed_by
    opened = await pulls.of_incident(
        session,
        investigation_id,
        incident_id,
        investigation.cluster_id,
        change.target if change else None,
        org_of(user),
    )
    await pulls.refresh(session, opened)
    shown = [
        pulls.to_out(p) for p in opened if user.access.can("investigate", p.cluster_id, p.namespace)
    ]
    if change is None or owner is None:
        return PullOffer(available=False, pulls=shown)
    if not user.access.can("fix", investigation.cluster_id, change.target.namespace):
        return PullOffer(available=False, pulls=shown)
    repo = repos.parse(owner.repo)
    if repo is None:
        return PullOffer(available=False, pulls=shown)
    name = f"{repo.host}/{repo.path}"
    cluster, namespace = investigation.cluster_id, change.target.namespace
    org = org_of(user)
    writer = await connections.for_owner(
        session, cluster, owner, namespace=namespace, write=True, org_id=org
    )
    if writer is None:
        reading = await connections.for_owner(
            session, cluster, owner, namespace=namespace, org_id=org
        )
        why = (
            f"The Git connection {reading.name} may not open pull requests. An admin can allow "
            "it in Settings"
            if reading
            else f"No Git connection covers {name}. An admin can add one in Settings"
        )
        return PullOffer(available=False, reason=why, repo=name, pulls=shown)
    if change.type == "env":
        return PullOffer(
            available=False,
            reason="Git would hold this value as plain text. Add it there by hand, from a Secret",
            repo=name,
            provider=writer.provider,
            pulls=shown,
        )
    return PullOffer(
        available=True, repo=name, provider=writer.provider, ask=plan.ask(change), pulls=shown
    )


@router.post("/investigations/{investigation_id}/pull-requests/preview")
async def pull_preview(
    investigation_id: str, body: ReviewIn, session: Session, registry: Registry, user: SignedInUser
) -> pulls.Proposal:
    """The exact change to the repository. Nothing is written anywhere."""
    _, _, request = await _pull_request(session, user, investigation_id, body)
    try:
        return await pulls.prepare(session, registry, request)
    except pulls.PullError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from None


@router.post("/investigations/{investigation_id}/pull-requests", status_code=201)
async def pull_open(
    investigation_id: str, body: PullIn, session: Session, registry: Registry, user: SignedInUser
) -> PulledOut:
    """Open the pull request that was previewed. KubeiQ never merges it."""
    _, _, request = await _pull_request(session, user, investigation_id, body)
    try:
        row = await pulls.open_change_pull_request(session, registry, request, expect=body.digest)
    except pulls.PullError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from None
    return pulls.to_out(row)
