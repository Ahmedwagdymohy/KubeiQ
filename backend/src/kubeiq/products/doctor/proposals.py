"""Change proposals from AI tools (ADR 0054): list them, review one as an Apply Fix, apply or
reject it.

Proposals arrive over MCP only (``mcp_tools.propose_change``). Deciding on one is for a person:
none of these routes is ``@reads``, so no token can review, apply or reject.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth.deps import CurrentUser, SignedInUser
from kubeiq.clusters.registry import ClusterRegistry, get_registry
from kubeiq.db.session import get_session
from kubeiq.fixes import proposals, service
from kubeiq.fixes.models import ConfirmIn, FixOut, Review
from kubeiq.fixes.proposals import ProposalOut, Status
from kubeiq.fixes.verify import checker
from kubeiq.investigations.reading import find_diagnosis, readable

router = APIRouter(prefix="/proposals", tags=["fixes"])

Session = Annotated[AsyncSession, Depends(get_session)]
Registry = Annotated[ClusterRegistry, Depends(get_registry)]


class OpenCount(BaseModel):
    open: int


@router.get("", response_model=list[ProposalOut])
async def list_proposals(
    session: Session,
    user: CurrentUser,
    status: Annotated[Status | None, Query()] = None,
    investigation_id: Annotated[str | None, Query(max_length=64)] = None,
    incident_id: Annotated[str | None, Query(max_length=512)] = None,
) -> list[ProposalOut]:
    rows = await proposals.listed(
        session, user, status=status, investigation_id=investigation_id, incident_id=incident_id
    )
    return [proposals.to_out(row, user) for row in rows]


@router.get("/count", response_model=OpenCount)
async def count_proposals(session: Session, user: CurrentUser) -> OpenCount:
    return OpenCount(open=await proposals.count_open(session, user))


@router.post("/{proposal_id}/review", response_model=Review)
async def review(
    proposal_id: str, session: Session, registry: Registry, user: SignedInUser
) -> Review:
    """The proposed change, tried by the API server (a dry run). Nothing changes yet."""
    row = await proposals.get(session, user, proposal_id)
    investigation = await readable(session, user, row.investigation_id)
    diagnosis = find_diagnosis(investigation, row.incident_id)
    return await proposals.review(
        service.Caller(session, registry, user), row, investigation, diagnosis
    )


@router.post("/{proposal_id}/apply", response_model=FixOut)
async def apply(
    proposal_id: str, body: ConfirmIn, session: Session, registry: Registry, user: SignedInUser
) -> FixOut:
    """Apply the review this person made, through the same gate as every fix (ADR 0009)."""
    row = await proposals.get(session, user, proposal_id)
    fix = await proposals.apply(service.Caller(session, registry, user), row, body.confirm)
    checker.start(fix.id, registry)
    return service.to_out(fix)


@router.post("/{proposal_id}/reject", response_model=ProposalOut)
async def reject(proposal_id: str, session: Session, user: SignedInUser) -> ProposalOut:
    row = await proposals.get(session, user, proposal_id)
    return proposals.to_out(await proposals.reject(session, user, row), user)
