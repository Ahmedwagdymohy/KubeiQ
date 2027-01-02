"""Supply chain API (/api/v1/security/supply), part of Cluster Security (ADR 0073)."""

import asyncio
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository
from kubeiq.auth.deps import AdminUser, CurrentUser, Principal, SignedInUser, check
from kubeiq.clusters.base import ClusterNotFoundError
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.registry import ClusterRegistry, get_registry
from kubeiq.core.bodies import read_limited
from kubeiq.db.models import DEFAULT_ORG, SupplySigner, VexStatement
from kubeiq.db.session import get_session
from kubeiq.investigations.models import UtcDatetime
from kubeiq.products.security import supply, tools
from kubeiq.products.security.models import SETTLED
from kubeiq.settings import registries

router = APIRouter(prefix="/supply", tags=["security"])

Session = Annotated[AsyncSession, Depends(get_session)]
Registry = Annotated[ClusterRegistry, Depends(get_registry)]
ClusterId = Annotated[str, Query(min_length=1)]
# One at a time per cluster: each run downloads from registries.
_verifying: set[str] = set()
_sboms = asyncio.Semaphore(2)
_sbom_users: set[str] = set()  # who has one being made


class ImageOut(supply.RunningImage):
    check: supply.Check | None = None


class SupplyOut(BaseModel):
    images: list[ImageOut] = []
    problem: str | None = None  # the cluster could not be read
    signers: int = 0
    can_verify: bool = False  # needs to investigate the whole cluster
    cosign: str  # the version signatures are verified with
    statements: int = 0  # VEX


def _namespaces(user: Principal, cluster_id: str) -> set[str] | None:
    clusters = user.access.clusters()
    if not user.is_admin and clusters is not None and cluster_id not in clusters:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your projects do not include this cluster")
    return user.access.namespaces(cluster_id)


async def _running(
    registry: ClusterRegistry, cluster_id: str, namespaces: set[str] | None
) -> list[supply.RunningImage]:
    try:
        api = registry.api_client(cluster_id)
    except ClusterNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    return await asyncio.to_thread(supply.running, api, namespaces)


@router.get("", response_model=SupplyOut)
async def get_supply(
    session: Session, registry: Registry, user: CurrentUser, cluster_id: ClusterId
) -> SupplyOut:
    """The images running now in the namespaces the reader may see, with their last check."""
    namespaces = _namespaces(user, cluster_id)
    out = SupplyOut(
        signers=len(await supply.signers(session)),
        can_verify=user.access.can("investigate", cluster_id, None),
        cosign=tools.REGISTRY["cosign"].version,
        statements=len(await supply.statements(session)),
    )
    try:
        images = await _running(registry, cluster_id, namespaces)
    except HTTPException:
        raise
    except Exception as exc:
        out.problem = describe_error(exc)
        return out
    checks = await supply.remembered(session, cluster_id)
    out.images = [
        ImageOut(**image.model_dump(), check=checks.get(f"{image.image} {image.digest}"))
        for image in images
    ]
    return out


@router.post("/verify", response_model=SupplyOut)
async def verify(
    session: Session, registry: Registry, user: CurrentUser, cluster_id: ClusterId
) -> SupplyOut:
    """Verify the signature of every running image. Like a scan: for the whole cluster."""
    check(user, "investigate", cluster_id, None)
    trusted = await supply.signers(session)
    if cluster_id in _verifying:
        raise HTTPException(status.HTTP_409_CONFLICT, "Signatures are being verified already")
    _verifying.add(cluster_id)
    try:
        images = await _running(registry, cluster_id, None)
        logins, _ = await registries.credentials(session)
        checks = await supply.verify(images, trusted, logins)
        await supply.remember(session, cluster_id, checks)
    except (supply.SupplyError, tools.ToolError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, describe_error(exc)) from exc
    finally:
        _verifying.discard(cluster_id)
    verified = sum(1 for c in checks if c.state == "verified")
    await repository.record(
        session,
        user.username,
        "security.signatures",
        cluster_id=cluster_id,
        detail=f"{verified} of {len(checks)} images verified",
    )
    await session.commit()
    return await get_supply(session, registry, user, cluster_id)


class SbomIn(BaseModel):
    image: str = Field(min_length=1, max_length=500)
    format: supply.SbomFormat = "cyclonedx"


@router.post("/sbom")
async def make_sbom(
    body: SbomIn,
    session: Session,
    registry: Registry,
    user: SignedInUser,
    cluster_id: ClusterId,
) -> Response:
    """The SBOM of one image the reader's namespaces run. Read from the registry on request.

    It pulls an image for minutes, so it is asked for, not linked to: a signed-in person, one at
    a time each, two at a time in all, and nothing waits in a queue. Not ``@reads``: an API token
    cannot start it."""
    namespaces = _namespaces(user, cluster_id)
    try:
        images = await _running(registry, cluster_id, namespaces)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, describe_error(exc)) from exc
    found = next((i for i in images if i.image == body.image), None)
    if found is None:  # never a way to make KubeiQ fetch an image of the caller's choosing
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No running pod you can see uses this image")
    if user.user_id in _sbom_users:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "You already have an SBOM being made. Wait for it"
        )
    if _sboms.locked():
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Two SBOMs are being made now. Try again in a few minutes",
        )
    # Nothing is awaited between the two checks above and taking the place: a second request
    # cannot slip in and wait in a queue.
    _sbom_users.add(user.user_id)
    try:
        async with _sboms:
            logins, _ = await registries.credentials(session)
            await session.close()  # nothing of the database is held while an image is pulled
            data = await supply.sbom(found.reference, body.format, logins)
    except (supply.SupplyError, tools.ToolError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    finally:
        _sbom_users.discard(user.user_id)
    name = supply.repository(body.image).rsplit("/", 1)[-1]
    ending = "cdx.json" if body.format == "cyclonedx" else "spdx.json"
    return Response(
        data,
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{name}.{ending}"'},
    )


# --- signers ------------------------------------------------------------------------------------


@router.get("/signers", response_model=list[supply.SignerOut])
async def list_signers(session: Session, user: CurrentUser) -> list[supply.SignerOut]:
    rows = await supply.signers(session)
    return [supply.SignerOut.model_validate(r, from_attributes=True) for r in rows]


@router.post("/signers", response_model=supply.SignerOut, status_code=status.HTTP_201_CREATED)
async def add_signer(body: supply.SignerIn, session: Session, admin: AdminUser) -> supply.SignerOut:
    try:
        body = body.checked()
    except supply.SupplyError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    if len(await supply.signers(session)) >= 100:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "100 signers at most")
    row = SupplySigner(**body.model_dump(), created_by=admin.username)
    session.add(row)
    await repository.record(session, admin.username, "security.signer.add", target=body.name)
    await session.commit()
    return supply.SignerOut.model_validate(row, from_attributes=True)


@router.delete("/signers/{signer_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_signer(signer_id: str, session: Session, admin: AdminUser) -> None:
    row = await session.get(SupplySigner, signer_id)
    if row is None or row.org_id != DEFAULT_ORG:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such signer")
    await session.delete(row)
    await repository.record(session, admin.username, "security.signer.remove", target=row.name)
    await session.commit()


# --- VEX ----------------------------------------------------------------------------------------


class VexDocument(BaseModel):
    document: str
    name: str
    author: str
    statements: int
    settled: int  # not affected or fixed: moved down in Vulnerabilities
    uploaded_by: str
    created_at: UtcDatetime


def _documents(rows: list[VexStatement]) -> list[VexDocument]:
    found: dict[str, VexDocument] = {}
    for row in rows:
        doc = found.setdefault(
            row.document,
            VexDocument(
                document=row.document,
                name=row.document_name,
                author=row.author,
                statements=0,
                settled=0,
                uploaded_by=row.uploaded_by,
                created_at=row.created_at,
            ),
        )
        doc.statements += 1
        doc.settled += row.status in SETTLED
    return list(found.values())


@router.get("/vex", response_model=list[VexDocument])
async def list_vex(session: Session, user: CurrentUser) -> list[VexDocument]:
    return _documents(await supply.statements(session))


@router.post("/vex", response_model=VexDocument, status_code=status.HTTP_201_CREATED)
async def upload_vex(request: Request, session: Session, admin: AdminUser) -> VexDocument:
    """An OpenVEX document as the request body. It lowers vulnerabilities for everyone, so only
    an admin adds one, and it is recorded."""
    try:
        data = await read_limited(request, supply.MAX_VEX_BYTES, 30)
    except TimeoutError as exc:
        raise HTTPException(status.HTTP_408_REQUEST_TIMEOUT, "The upload took too long") from exc
    if data is None:
        raise HTTPException(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "A VEX document can be 2 MB at most"
        )
    try:
        name, author, parsed = supply.parse_vex(data)
    except supply.SupplyError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    known = await supply.statements(session)
    if len({s.document for s in known}) >= 200:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "200 VEX documents at most")
    document = str(uuid.uuid4())
    rows = [
        VexStatement(
            document=document,
            document_name=name or "OpenVEX document",
            author=author or "Unknown",
            uploaded_by=admin.username,
            **statement.model_dump(),
        )
        for statement in parsed
    ]
    session.add_all(rows)
    await repository.record(
        session,
        admin.username,
        "security.vex.add",
        target=name or document,
        detail=f"{len(rows)} statements by {author or 'an unnamed author'}",
    )
    await session.commit()
    return _documents(rows)[0]


@router.delete("/vex/{document}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_vex(document: str, session: Session, admin: AdminUser) -> None:
    query = select(VexStatement.document_name).where(
        VexStatement.org_id == DEFAULT_ORG, VexStatement.document == document
    )
    name = (await session.execute(query.limit(1))).scalar_one_or_none()
    if name is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such document")
    await session.execute(
        delete(VexStatement).where(
            VexStatement.org_id == DEFAULT_ORG, VexStatement.document == document
        )
    )
    await repository.record(session, admin.username, "security.vex.remove", target=name)
    await session.commit()
