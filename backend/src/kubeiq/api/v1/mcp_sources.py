"""MCP servers whose tools the agent may call (Settings, admins only, in person). ADR 0055."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository as audit
from kubeiq.auth.deps import AdminUser, require_admin
from kubeiq.db.models import McpSource
from kubeiq.db.session import get_session
from kubeiq.mcp_sources import service
from kubeiq.mcp_sources.client import SourceError
from kubeiq.mcp_sources.service import SourceIn, SourceOut, TickIn

router = APIRouter(
    prefix="/settings/mcp-sources", tags=["settings"], dependencies=[Depends(require_admin)]
)
Session = Annotated[AsyncSession, Depends(get_session)]


async def _row(session: AsyncSession, source_id: str) -> McpSource:
    row = await service.get(session, source_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such MCP server")
    return row


_MODES = {"identifiers": "identifiers only", "text": "any text, also read in a cluster"}


def _refuse(exc: SourceError) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))


async def _listed(session: AsyncSession, row: McpSource, username: str) -> None:
    """Ask the server for its tools. A server that does not answer is saved all the same, with
    the reason shown: the admin may have added it before it is up."""
    try:
        lost = await service.refresh(session, row)
    except SourceError:
        return
    if lost:
        await audit.record(
            session,
            username,
            "settings.mcp_source.tools",
            target=row.name,
            detail=f"Changed on the server, no longer allowed: {', '.join(lost)[:400]}",
        )


@router.get("", response_model=list[SourceOut])
async def list_sources(session: Session) -> list[SourceOut]:
    return [await service.view(session, row) for row in await service.rows(session)]


@router.post("", response_model=SourceOut, status_code=status.HTTP_201_CREATED)
async def add_source(body: SourceIn, session: Session, user: AdminUser) -> SourceOut:
    """Add a server and list its tools. None of them is callable until it is ticked."""
    try:
        row = await service.save(session, body, None)
    except SourceError as exc:
        raise _refuse(exc) from exc
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "This name is taken") from exc
    detail = (
        f"{row.url}, headers: {', '.join(row.header_names or []) or 'none'}, "
        f"arguments: {_MODES[service.mode_of(row)]}"
    )
    await audit.record(
        session, user.username, "settings.mcp_source.add", target=row.name, detail=detail
    )
    await _listed(session, row, user.username)
    return await service.view(session, row)


@router.put("/{source_id}", response_model=SourceOut)
async def edit_source(
    source_id: str, body: SourceIn, session: Session, user: AdminUser
) -> SourceOut:
    saved = await _row(session, source_id)
    moved = saved.url != body.url.strip()
    mode = service.mode_of(saved)
    try:
        row = await service.save(session, body, saved)
    except SourceError as exc:
        raise _refuse(exc) from exc
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "This name is taken") from exc
    detail = (
        f"{row.url}, headers: {', '.join(row.header_names or []) or 'none'}"
        f"{'' if body.headers is not None else ' (same values)'}"
        f"{'' if row.enabled else ', turned off'}"
        f"{'' if service.mode_of(row) == mode else ', arguments: ' + _MODES[service.mode_of(row)]}"
        f"{', new address: every tool has to be allowed again' if moved else ''}"
    )
    await audit.record(
        session, user.username, "settings.mcp_source.edit", target=row.name, detail=detail
    )
    if moved:
        await _listed(session, row, user.username)
    return await service.view(session, row)


@router.delete("/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_source(source_id: str, session: Session, user: AdminUser) -> None:
    row = await _row(session, source_id)
    name = row.name
    await service.remove(session, row)
    await audit.record(session, user.username, "settings.mcp_source.remove", target=name)


@router.post("/{source_id}/refresh", response_model=SourceOut)
async def refresh_source(source_id: str, session: Session, user: AdminUser) -> SourceOut:
    """Ask the server what it offers now. A tool that changed loses its tick."""
    row = await _row(session, source_id)
    try:
        lost = await service.refresh(session, row)
    except SourceError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    if lost:
        await audit.record(
            session,
            user.username,
            "settings.mcp_source.tools",
            target=row.name,
            detail=f"Changed on the server, no longer allowed: {', '.join(lost)[:400]}",
        )
    return await service.view(session, row)


@router.put("/{source_id}/tools", response_model=SourceOut)
async def allow_tools(source_id: str, body: TickIn, session: Session, user: AdminUser) -> SourceOut:
    """Which tools the agent may call. Only read-only ones, as they were shown."""
    row = await _row(session, source_id)
    try:
        added, dropped = await service.tick(session, row, body)
    except SourceError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    if added or dropped:
        detail = "; ".join(
            f"{label}: {', '.join(names)[:200]}"
            for label, names in (("Allowed", added), ("No longer allowed", dropped))
            if names
        )
        await audit.record(
            session, user.username, "settings.mcp_source.tools", target=row.name, detail=detail
        )
    return await service.view(session, row)
