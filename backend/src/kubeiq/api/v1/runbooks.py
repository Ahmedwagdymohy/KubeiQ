"""Runbooks: everyone signed in reads them, admins write them (Settings)."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository as audit
from kubeiq.auth.deps import AdminUser, CurrentUser
from kubeiq.db.session import get_session
from kubeiq.runbooks import service
from kubeiq.runbooks.models import RunbookIn, RunbookOut

router = APIRouter(prefix="/runbooks", tags=["runbooks"])
Session = Annotated[AsyncSession, Depends(get_session)]


def _about(kind: str, value: str) -> str:
    return f"For {'the problem' if kind == 'problem' else 'alerts with'} {value}"


@router.get("", response_model=list[RunbookOut])
async def list_runbooks(session: Session, user: CurrentUser) -> list[RunbookOut]:
    """A team's runbooks are for the whole team: they name no cluster and no namespace."""
    return [service.out(row) for row in await service.rows(session)]


@router.post("", response_model=RunbookOut, status_code=status.HTTP_201_CREATED)
async def add_runbook(body: RunbookIn, session: Session, user: AdminUser) -> RunbookOut:
    try:
        row = await service.create(session, body, user.username)
    except service.TooManyError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    detail = _about(row.match_kind, row.match_value)
    await audit.record(session, user.username, "runbook.add", target=row.title, detail=detail)
    return service.out(row)


@router.put("/{runbook_id}", response_model=RunbookOut)
async def edit_runbook(
    runbook_id: str, body: RunbookIn, session: Session, user: AdminUser
) -> RunbookOut:
    row = await service.update(session, runbook_id, body, user.username)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such runbook")
    detail = _about(row.match_kind, row.match_value)
    await audit.record(session, user.username, "runbook.edit", target=row.title, detail=detail)
    return service.out(row)


@router.delete("/{runbook_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_runbook(runbook_id: str, session: Session, user: AdminUser) -> None:
    row = await service.remove(session, runbook_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such runbook")
    detail = _about(row.match_kind, row.match_value)
    await audit.record(session, user.username, "runbook.remove", target=row.title, detail=detail)
