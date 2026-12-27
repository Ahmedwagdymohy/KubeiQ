"""Team Memory (ADR 0025): notes on how incidents ended, and what admins decide about it."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository as audit
from kubeiq.auth.deps import AdminUser, CurrentUser, check
from kubeiq.db.session import get_session
from kubeiq.memory import conclusions, service
from kubeiq.memory.models import DismissIn, Episode, MemorySettings, NoteIn, RuleCandidate

router = APIRouter(prefix="/memory", tags=["memory"])
Session = Annotated[AsyncSession, Depends(get_session)]


@router.put("/{memory_id}/note", response_model=Episode)
async def put_note(memory_id: str, body: NoteIn, session: Session, user: CurrentUser) -> Episode:
    """Add, correct or remove (empty) the note on how one incident ended."""
    episode = await service.get(session, user.access, memory_id)
    if episode is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    check(user, "notes", episode.cluster_id, episode.namespace)
    await service.set_note(session, memory_id, body.note, user.username)
    # That it was written, not what: the log is read by people who may not read the namespace.
    await audit.record(
        session,
        user.username,
        "memory.note",
        target=episode.workload,
        cluster_id=episode.cluster_id,
        namespace=episode.namespace,
        detail=None if body.note.strip() else "removed",
    )
    saved = await service.get(session, user.access, memory_id)
    if saved is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    return saved


@router.get("/settings", response_model=MemorySettings)
async def get_settings(session: Session, _: AdminUser) -> MemorySettings:
    return await service.load(session)


@router.put("/settings", response_model=MemorySettings)
async def put_settings(body: MemorySettings, session: Session, admin: AdminUser) -> MemorySettings:
    """Fewer days forget the older ones at once."""
    await service.save(session, body)
    await service.prune(session, datetime.now(UTC))
    detail = f"{body.days} days" if body.days else "off"
    await audit.record(session, admin.username, "settings.memory", detail=detail)
    return body


@router.get("/candidates", response_model=list[RuleCandidate])
async def list_candidates(session: Session, admin: AdminUser) -> list[RuleCandidate]:
    """AI conclusions that keep coming back: candidates for new rules."""
    return await conclusions.candidates(session, admin.access, datetime.now(UTC))


@router.post("/candidates/dismiss", status_code=status.HTTP_204_NO_CONTENT)
async def dismiss_candidate(body: DismissIn, session: Session, admin: AdminUser) -> None:
    if not await conclusions.dismiss(session, body.cluster_id, body.signature):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    await audit.record(session, admin.username, "memory.dismiss", cluster_id=body.cluster_id)
