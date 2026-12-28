"""Private image registries for security scans (Settings, admins only)."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository as audit
from kubeiq.auth.deps import AdminUser, require_admin
from kubeiq.db.session import get_session
from kubeiq.settings import registries
from kubeiq.settings.registries import RegistryIn, RegistryOut

router = APIRouter(
    prefix="/settings/registries", tags=["settings"], dependencies=[Depends(require_admin)]
)
Session = Annotated[AsyncSession, Depends(get_session)]


@router.get("", response_model=list[RegistryOut])
async def list_registries(session: Session) -> list[RegistryOut]:
    return [registries.view(r) for r in await registries.rows(session)]


@router.put("", response_model=RegistryOut)
async def save_registry(body: RegistryIn, session: Session, user: AdminUser) -> RegistryOut:
    """Add a registry, or replace the credentials saved for its host."""
    try:
        row, created = await registries.save(session, body, user.username, datetime.now(UTC))
    except registries.RegistryError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "It was added just now. Reload") from exc
    result = registries.view(row)
    detail = f"User {row.username}" + ("" if body.password else ", same password")
    action = "settings.registry.add" if created else "settings.registry.edit"
    await audit.record(session, user.username, action, target=result.host, detail=detail)
    return result


@router.delete("/{host}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_registry(host: str, session: Session, user: AdminUser) -> None:
    if not await registries.remove(session, host):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such registry")
    await audit.record(session, user.username, "settings.registry.remove", target=host)
