"""Add and remove the license key (admins only). ``GET /api/v1/plan`` in core shows it."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository as audit
from kubeiq.auth.deps import AdminUser
from kubeiq.auth.plan import LicenseInfo
from kubeiq.core import hosted
from kubeiq.db.session import get_session
from kubeiq_ee.licensing.manager import LicenseManager
from kubeiq_ee.licensing.token import LicenseError

SessionDep = Annotated[AsyncSession, Depends(get_session)]


class LicenseIn(BaseModel):
    key: SecretStr  # secret, so an error response never repeats it


def build_router(manager: LicenseManager) -> APIRouter:
    # On KubeiQ Cloud the plan comes with the subscription (KUBEIQ_LICENSE_KEY, ADR 0085).
    router = APIRouter(
        prefix="/settings/license",
        tags=["settings"],
        dependencies=[Depends(hosted.self_hosted_only)],
    )

    @router.put("", response_model=LicenseInfo)
    async def put_license(
        body: LicenseIn, session: SessionDep, admin: AdminUser
    ) -> LicenseInfo | None:
        try:
            found = await manager.save(session, body.key.get_secret_value())
        except LicenseError as exc:
            await audit.record(
                session, admin.username, "settings.license.add", detail=str(exc), ok=False
            )
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
        await audit.record(
            session,
            admin.username,
            "settings.license.add",
            target=found.id,
            detail=f"{found.plan.capitalize()} for {found.customer}, until {found.expires}",
        )
        return manager.entitlements().license

    @router.delete("", status_code=status.HTTP_204_NO_CONTENT)
    async def delete_license(session: SessionDep, admin: AdminUser) -> None:
        current = manager.entitlements().license
        if current is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no license key to remove")
        if current.source == "environment":
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "This license key comes from KUBEIQ_LICENSE_KEY. Remove it there and restart",
            )
        await manager.remove(session)
        await audit.record(
            session,
            admin.username,
            "settings.license.remove",
            target=current.id,
            detail=f"{current.plan} for {current.customer}" if current.plan else None,
        )

    return router
