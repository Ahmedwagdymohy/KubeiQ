"""Public links to incident reports (ADR 0029): the one route that opens them without signing in,
and the routes to list and revoke them. They are made in Cluster Doctor (products/doctor/shares.py),
and the ones that exist go on without it: a link opens a stored copy."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository
from kubeiq.auth.deps import SignedInUser
from kubeiq.db.models import ReportShare, User
from kubeiq.db.session import get_session
from kubeiq.settings.service import sharing_enabled
from kubeiq.sharing import service
from kubeiq.sharing.models import (
    OpenedReport,
    OpenIn,
    SharesOut,
)

public = APIRouter(tags=["shares"])
router = APIRouter(tags=["shares"])

Session = Annotated[AsyncSession, Depends(get_session)]

# On every answer of the public route, refusals included.
_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow, noarchive",
}


@public.post("/shared-report", response_model=OpenedReport)
async def open_report(
    body: OpenIn, request: Request, response: Response, session: Session
) -> OpenedReport:
    """The copy behind a link. The token comes in the body, so no address with it in ends up in a
    log. Who is asking is not looked at: a session or an API token changes nothing here."""
    # Behind the proxy this is the reader's own address (uvicorn --proxy-headers).
    if not service.opens.allow(request.client.host if request.client else ""):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many requests. Try again in a minute",
            headers={**_HEADERS, "Retry-After": "60"},
        )
    found = await service.open_link(session, body.token)
    if found is None:  # unknown, expired, revoked, turned off: nobody learns which
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This link does not work", headers=_HEADERS)
    response.headers.update(_HEADERS)
    return found


@router.get("/shares", response_model=SharesOut)
async def list_shares(user: SignedInUser, session: Session) -> SharesOut:
    """The caller's links that have not expired; everybody's for admins."""
    await service.forget_expired(session)
    owner = await repository.user_row(session, user.user_id, user.username)
    rows = await service.list_links(session, None if user.is_admin else owner.id)
    return SharesOut(
        enabled=await sharing_enabled(session),
        items=[service.to_out(r, u, await service.stands(session, r, u)) for r, u in rows],
    )


@router.delete("/shares/{share_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_share(share_id: str, user: SignedInUser, session: Session) -> None:
    row = await session.get(ReportShare, share_id)
    owner = await repository.user_row(session, user.user_id, user.username)
    if row is None or not (user.is_admin or row.user_id == owner.id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Link not found")
    title, cluster_id, namespace = row.title, row.cluster_id, row.namespace
    creator = await session.get(User, row.user_id)
    await session.delete(row)
    await session.commit()
    others = creator is not None and creator.id != owner.id
    await repository.record(
        session,
        user.username,
        "report.share.revoke",
        target=title,
        cluster_id=cluster_id,
        namespace=namespace,
        detail=f"Made by {creator.username}" if creator and others else None,
    )
