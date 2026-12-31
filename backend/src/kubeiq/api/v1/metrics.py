"""A cluster's Prometheus-compatible metrics: the source admins save, and history for charts.

The browser never sends PromQL. Charts ask for one of a few named measures of one namespace, and
the query is built here, so a user sees metrics only of namespaces their projects cover.
"""

import asyncio
import re
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository as audit
from kubeiq.auth.deps import AdminUser, CurrentUser, check
from kubeiq.clusters.base import ClusterNotFoundError
from kubeiq.clusters.registry import ClusterRegistry, get_registry
from kubeiq.core import addresses
from kubeiq.db.session import get_session
from kubeiq.metrics import service
from kubeiq.metrics.models import MetricsConfig, MetricsError, Series
from kubeiq.metrics.service import Candidate, SavedSource
from kubeiq.metrics.tools import QUESTIONS, build_query
from kubeiq.settings import crypto

router = APIRouter(prefix="/metrics", tags=["metrics"])
Session = Annotated[AsyncSession, Depends(get_session)]
Registry = Annotated[ClusterRegistry, Depends(get_registry)]
Cluster = Annotated[str, Query(alias="cluster_id", min_length=1, max_length=512)]
_NAME = re.compile(r"^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$")
Measure = Literal["cpu", "memory", "throttling", "restarts", "network_errors"]


class SourceIn(BaseModel):
    config: MetricsConfig
    # None keeps the saved token or password; the form never gets it back.
    secret: str | None = Field(default=None, max_length=4096)


class TestResult(BaseModel):
    ok: bool
    detail: str | None = None  # why not, in words for the form
    targets: int = 0  # how many targets the endpoint scrapes
    containers: bool = False  # container CPU and memory are there (cAdvisor)
    throttling: bool = False
    kube_state: bool = False  # kube-state-metrics


class Status(BaseModel):
    connected: bool


class History(BaseModel):
    what: Measure
    unit: str
    query: str
    series: list[Series]
    truncated: bool = False


def _known(registry: ClusterRegistry, cluster_id: str) -> None:
    if cluster_id not in {c.id for c in registry.list_clusters()}:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such cluster")


async def _reachable(config: MetricsConfig) -> None:
    """Where only public addresses are called (KubeiQ Cloud, or KUBEIQ_ALLOW_PRIVATE_SOURCES
    off), an address that is not one is refused when it is saved, not only when it is used."""
    if config.mode != "url" or addresses.private_sources_allowed():
        return
    try:
        await asyncio.to_thread(addresses.may_call, str(config.url))
    except (addresses.NotAllowedError, OSError, ValueError):
        host = urlsplit(str(config.url)).hostname or "This"
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"{host} is not a public address, and this KubeiQ calls only public addresses",
        ) from None


@router.get("/source", response_model=SavedSource | None)
async def get_source(cluster_id: Cluster, session: Session, _: AdminUser) -> SavedSource | None:
    return await service.get(session, cluster_id)


@router.put("/source", response_model=SavedSource)
async def save_source(
    cluster_id: Cluster, body: SourceIn, session: Session, registry: Registry, user: AdminUser
) -> SavedSource:
    _known(registry, cluster_id)
    await _reachable(body.config)
    try:
        await service.save(session, cluster_id, body.config, body.secret, user.username)
    except service.MovedError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    where = body.config.url or f"Service {body.config.namespace}/{body.config.service}"
    await audit.record(
        session, user.username, "metrics.source.save", target=where, cluster_id=cluster_id
    )
    saved = await service.get(session, cluster_id)
    assert saved is not None  # noqa: S101 - saved in this request
    return saved


@router.delete("/source", status_code=status.HTTP_204_NO_CONTENT)
async def remove_source(cluster_id: Cluster, session: Session, user: AdminUser) -> None:
    if not await service.forget(session, cluster_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This cluster has no metrics source")
    await audit.record(session, user.username, "metrics.source.remove", cluster_id=cluster_id)


@router.post("/source/test", response_model=TestResult)
async def test_source(
    cluster_id: Cluster, body: SourceIn, session: Session, registry: Registry, user: AdminUser
) -> TestResult:
    """Try a source before saving it. With no secret in the body, the saved one is used, and
    only for the server it was saved for."""
    try:
        config, secret = await service.with_saved(session, cluster_id, body.config, body.secret)
    except service.MovedError as exc:
        return TestResult(ok=False, detail=str(exc))
    except crypto.SecretError:
        return TestResult(ok=False, detail="The saved secret cannot be read. Enter it again")
    where = config.url or f"Service {config.namespace}/{config.service}"
    await audit.record(
        session, user.username, "metrics.source.test", target=where, cluster_id=cluster_id
    )
    try:
        api = registry.api_client(cluster_id) if config.mode == "service" else None
        found: dict[str, Any] = await service.test(service.build(config, secret, api))
    except ClusterNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except MetricsError as exc:
        return TestResult(ok=False, detail=str(exc))
    return TestResult(**found)


@router.get("/discover", response_model=list[Candidate])
async def discover(cluster_id: Cluster, registry: Registry, _: AdminUser) -> list[Candidate]:
    """Services in the cluster that look like a Prometheus-compatible API."""
    try:
        return await service.discover(registry.api_client(cluster_id))
    except ClusterNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except Exception:
        return []  # the form still takes an address typed by hand


@router.get("/status", response_model=Status)
async def source_status(cluster_id: Cluster, session: Session, user: CurrentUser) -> Status:
    """Whether this cluster has metrics, so the app knows to offer history charts."""
    allowed = user.access.clusters()
    if not user.is_admin and allowed is not None and cluster_id not in allowed:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your projects do not include this cluster")
    return Status(connected=await service.get(session, cluster_id) is not None)


@router.get("/history", response_model=History)
async def history(
    cluster_id: Cluster,
    session: Session,
    registry: Registry,
    user: CurrentUser,
    namespace: Annotated[str, Query(min_length=1, max_length=253)],
    pod: Annotated[str, Query(min_length=1, max_length=253, description="A pod or a workload")],
    owner: Literal["pod", "workload"] = "workload",
    what: Measure = "cpu",
    minutes: Annotated[int, Query(ge=5, le=30 * 24 * 60)] = 60,
) -> History:
    """One measure of a workload's pods over time, for the charts in Cluster Manager."""
    check(user, "read", cluster_id, namespace)
    if not _NAME.fullmatch(namespace) or not _NAME.fullmatch(pod):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Not a Kubernetes name")
    source = await service.source_for(session, registry, cluster_id)
    if source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This cluster has no metrics source")
    start, end = service.window(minutes)
    query = build_query(what, namespace, pod, owner)
    try:
        result = await source.range(query, start, end)
    except MetricsError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    return History(
        what=what,
        unit=QUESTIONS[what][0],
        query=query,
        series=result.series,
        truncated=result.truncated,
    )
