"""Policy Management API (/api/v1/security/admission), part of Cluster Security (ADR 0074)."""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository
from kubeiq.auth.deps import CurrentUser, Principal
from kubeiq.clusters.base import ClusterNotFoundError
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.registry import ClusterRegistry, get_registry
from kubeiq.core import proposals
from kubeiq.db.session import get_session
from kubeiq.products.security import admission

router = APIRouter(prefix="/admission", tags=["security"])

Session = Annotated[AsyncSession, Depends(get_session)]
Registry = Annotated[ClusterRegistry, Depends(get_registry)]
ClusterId = Annotated[str, Query(min_length=1)]


class AdmissionOut(admission.PolicyState):
    problem: str | None = None  # the cluster could not be read
    can_propose: bool = False  # a Git repository is connected and the reader may use it


def _namespaces(user: Principal, cluster_id: str) -> set[str] | None:
    clusters = user.access.clusters()
    if not user.is_admin and clusters is not None and cluster_id not in clusters:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your projects do not include this cluster")
    return user.access.namespaces(cluster_id)


async def _read(registry: ClusterRegistry, cluster_id: str) -> admission.PolicyState:
    try:
        api = registry.api_client(cluster_id)
    except ClusterNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    return await asyncio.to_thread(admission.read, api)


def _may_propose(user: Principal, cluster_id: str) -> bool:
    """A policy is for the whole cluster: so is proposing one."""
    return proposals.available() and user.access.can("edit", cluster_id, None)


@router.get("", response_model=AdmissionOut)
async def get_admission(
    registry: Registry, user: CurrentUser, cluster_id: ClusterId
) -> AdmissionOut:
    """The cluster's policies, read now, within the reader's namespaces."""
    namespaces = _namespaces(user, cluster_id)
    can = _may_propose(user, cluster_id)
    try:
        state = await _read(registry, cluster_id)
    except HTTPException:
        raise
    except Exception as exc:
        return AdmissionOut(problem=describe_error(exc), can_propose=can)
    return AdmissionOut(**admission.scoped(state, namespaces).model_dump(), can_propose=can)


@router.get("/templates", response_model=list[admission.Template])
async def get_templates(user: CurrentUser) -> list[admission.Template]:
    return admission.TEMPLATES


async def _engines(registry: ClusterRegistry, cluster_id: str) -> admission.Engines:
    try:
        return (await _read(registry, cluster_id)).engines
    except HTTPException:
        raise
    except Exception:
        return admission.Engines()  # a draft is still text; it says what it could not check


@router.post("/draft", response_model=admission.Draft)
async def draft(
    body: admission.DraftIn, registry: Registry, user: CurrentUser, cluster_id: ClusterId
) -> admission.Draft:
    """A policy as YAML. Nothing is applied."""
    _namespaces(user, cluster_id)
    try:
        return admission.draft(body, await _engines(registry, cluster_id))
    except admission.PolicyError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc


@router.post("/exception", response_model=admission.Draft)
async def draft_exception(
    body: admission.ExceptionIn, registry: Registry, user: CurrentUser, cluster_id: ClusterId
) -> admission.Draft:
    """An exception that ends, as YAML. Nothing is applied."""
    namespaces = _namespaces(user, cluster_id)
    if namespaces is not None and body.namespace not in namespaces:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Your projects do not include this namespace"
        )
    try:
        return admission.draft_exception(body, await _engines(registry, cluster_id))
    except admission.PolicyError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc


class ProposeIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    filename: str = Field(pattern=r"^[a-z0-9][a-z0-9.-]{0,120}\.yaml$")
    yaml: str = Field(min_length=1, max_length=100_000)


class ProposeOut(BaseModel):
    url: str


@router.post("/propose", response_model=ProposeOut)
async def propose(
    body: ProposeIn, session: Session, user: CurrentUser, cluster_id: ClusterId
) -> ProposeOut:
    """Hand a draft to the connected Git repository as a pull request. KubeiQ applies nothing:
    the policy reaches the cluster the way the repository's other files do."""
    if not user.access.can("edit", cluster_id, None):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Proposing a policy needs edit access to the whole cluster"
        )
    proposal = proposals.Proposal(
        title=body.title,
        summary="Drafted in KubeiQ, Cluster Security, Policies. Review before merging.",
        files=[proposals.ProposedFile(path=f"policies/{body.filename}", content=body.yaml)],
        cluster_id=cluster_id,
        requested_by=user.username,
    )
    try:
        url = await proposals.propose(proposal)
    except proposals.NotConnectedError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, f"{exc}. Copy the file instead") from exc
    except Exception as exc:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, f"The pull request was not opened: {exc}"
        ) from exc
    await repository.record(
        session,
        user.username,
        "security.policy.propose",
        target=body.filename,
        cluster_id=cluster_id,
        detail=url[:300],
    )
    await session.commit()
    return ProposeOut(url=url)
