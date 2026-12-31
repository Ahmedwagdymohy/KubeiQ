"""Cluster Manager API. Reads follow project access; changes are opt-in and audited."""

import asyncio
from collections.abc import Callable
from typing import Annotated, Any, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from kubeiq.auth import repository as audit
from kubeiq.auth.access import Permission
from kubeiq.auth.changes import allow_change
from kubeiq.auth.deps import CurrentUser, LoginThrottle, Principal, check, current_principal
from kubeiq.clusters.base import ClusterNotFoundError
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.kube import InvalidPathError, resource_path
from kubeiq.clusters.registry import ClusterRegistry, get_registry
from kubeiq.core import manifest_checks
from kubeiq.db.session import get_session, get_sessionmaker
from kubeiq.products.manager import actions, edit, helm, impact, resources, shell, tail, watch
from kubeiq.products.manager import namespace as namespaces
from kubeiq.products.manager.discovery import discover
from kubeiq.products.manager.models import (
    Action,
    ActionResult,
    Category,
    KubeEvent,
    ObjectDetail,
    PodLogs,
    ResourceList,
    SearchHit,
    WorkloadPod,
)

router = APIRouter(prefix="/manager", tags=["manager"])
_checks = LoginThrottle(limit=30, window=300)

# A log line's timestamp as Kubernetes writes it: RFC 3339, up to nanoseconds.
SINCE = r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,9})?(Z|[+-]\d\d:\d\d)$"

Registry = Annotated[ClusterRegistry, Depends(get_registry)]
ClusterId = Annotated[str, Query(min_length=1)]
T = TypeVar("T")


def _client(registry: ClusterRegistry, cluster_id: str) -> ApiClient:
    try:
        return registry.api_client(cluster_id)
    except ClusterNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# A cluster connected by an older KubeiQ has a role without the kinds added since.
NEEDS_ROLE = (
    "KubeiQ's access to this cluster does not include this. If the cluster was connected "
    "with an older KubeiQ, apply the read-only access again from Settings, Clusters"
)


async def _call[T](fn: Callable[..., T], *args: Any) -> T:
    try:
        return await asyncio.to_thread(fn, *args)
    except InvalidPathError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ApiException as exc:
        if exc.status == 404:
            raise HTTPException(status_code=404, detail="Not found in the cluster") from exc
        if exc.status == 403:
            raise HTTPException(status_code=502, detail=NEEDS_ROLE) from exc
        raise HTTPException(status_code=502, detail=describe_error(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=describe_error(exc)) from exc


def _see_cluster(user: Principal, cluster_id: str) -> None:
    allowed = user.access.clusters()
    if allowed is not None and cluster_id not in allowed:
        raise HTTPException(status_code=403, detail="Your projects do not include this cluster")


@router.get("/resources", response_model=list[Category])
async def list_kinds(
    registry: Registry, user: CurrentUser, cluster_id: ClusterId, refresh: bool = False
) -> list[Category]:
    _see_cluster(user, cluster_id)
    api = _client(registry, cluster_id)
    try:
        return await discover(cluster_id, api, refresh)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=describe_error(exc)) from exc


@router.get("/search", response_model=list[SearchHit])
async def search(
    registry: Registry,
    user: CurrentUser,
    cluster_id: ClusterId,
    q: Annotated[str, Query(min_length=1, max_length=100)],
) -> list[SearchHit]:
    """Find objects by name for the command palette, within what the user may read."""
    _see_cluster(user, cluster_id)
    allowed = user.access.namespaces(cluster_id)
    api = _client(registry, cluster_id)
    scope = None if allowed is None else sorted(allowed)
    return await _call(resources.search, cluster_id, api, q, scope)


@router.get("/list", response_model=ResourceList)
async def list_objects(
    registry: Registry,
    user: CurrentUser,
    cluster_id: ClusterId,
    version: str,
    resource: str,
    group: str = "",
    namespace: str | None = None,
) -> ResourceList:
    check(user, "read", cluster_id, namespace or None)
    api = _client(registry, cluster_id)
    return await _call(resources.list_resources, api, group, version, resource, namespace or None)


@router.get("/watch")
async def watch_objects(
    request: Request,
    registry: Registry,
    user: CurrentUser,
    cluster_id: ClusterId,
    version: str,
    resource: str,
    group: str = "",
    namespace: str | None = None,
) -> EventSourceResponse:
    """Server-sent events when objects of a kind change, batched, so lists update live."""
    check(user, "read", cluster_id, namespace or None)
    api = _client(registry, cluster_id)
    try:
        resource_path(group, version, resource, namespace or None)
    except InvalidPathError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    async def allowed() -> bool:
        return await _may_still(request, "read", cluster_id, namespace or None)

    stream = watch.changes(
        api,
        group,
        version,
        resource,
        namespace or None,
        request.is_disconnected,
        user.user_id,
        allowed,
    )
    return EventSourceResponse(stream, ping=15)


@router.get("/object", response_model=ObjectDetail)
async def get_object(
    registry: Registry,
    user: CurrentUser,
    cluster_id: ClusterId,
    version: str,
    resource: str,
    name: str,
    group: str = "",
    namespace: str | None = None,
) -> ObjectDetail:
    check(user, "read", cluster_id, namespace or None)
    api = _client(registry, cluster_id)
    return await _call(resources.get_object, api, group, version, resource, namespace or None, name)


@router.get("/events", response_model=list[KubeEvent])
async def object_events(
    registry: Registry,
    user: CurrentUser,
    cluster_id: ClusterId,
    kind: str,
    name: str,
    namespace: str | None = None,
) -> list[KubeEvent]:
    check(user, "read", cluster_id, namespace or None)
    api = _client(registry, cluster_id)
    return await _call(resources.events_for, api, kind, namespace or None, name)


@router.get("/feed", response_model=list[KubeEvent])
async def event_feed(
    registry: Registry,
    user: CurrentUser,
    cluster_id: ClusterId,
    namespace: str | None = None,
    warnings: bool = False,
    limit: Annotated[int, Query(ge=1, le=resources.FEED_LIMIT)] = 50,
) -> list[KubeEvent]:
    """The cluster's newest events, within the namespaces the user may read."""
    _see_cluster(user, cluster_id)
    if namespace:
        check(user, "read", cluster_id, namespace)
        scope: list[str] | None = [namespace]
    else:
        allowed = user.access.namespaces(cluster_id)
        scope = None if allowed is None else sorted(allowed)
    api = _client(registry, cluster_id)
    return await _call(resources.recent_events, api, scope, warnings, limit)


@router.get("/namespace", response_model=namespaces.NamespaceOverview)
async def namespace_overview(
    registry: Registry,
    user: CurrentUser,
    cluster_id: ClusterId,
    namespace: Annotated[str, Query(min_length=1)],
) -> namespaces.NamespaceOverview:
    """Usage, quotas and default limits of one namespace. Its health is ``/fleet/health``."""
    check(user, "read", cluster_id, namespace)
    api = _client(registry, cluster_id)
    return await _call(namespaces.overview, api, namespace)


@router.get("/helm/releases", response_model=helm.ReleaseList)
async def helm_releases(
    registry: Registry,
    user: CurrentUser,
    cluster_id: ClusterId,
    namespace: str | None = None,
) -> helm.ReleaseList:
    """Helm releases, from metadata only. Without a namespace: in every one the user may read."""
    _see_cluster(user, cluster_id)
    if namespace:
        check(user, "read", cluster_id, namespace)
        scope: list[str] | None = [namespace]
    else:
        allowed = user.access.namespaces(cluster_id)
        scope = None if allowed is None else sorted(allowed)
    api = _client(registry, cluster_id)
    return await _call(helm.releases, api, scope)


@router.get("/helm/release", response_model=helm.ReleaseDetail)
async def helm_release(
    registry: Registry,
    user: CurrentUser,
    cluster_id: ClusterId,
    namespace: Annotated[str, Query(min_length=1)],
    name: Annotated[str, Query(min_length=1)],
) -> helm.ReleaseDetail:
    """One release: its revisions, its objects in the namespaces the user may read, and commands."""
    check(user, "read", cluster_id, namespace)
    allowed = user.access.namespaces(cluster_id)
    scope = None if allowed is None else sorted(allowed)
    api = _client(registry, cluster_id)
    found = await _call(helm.release, api, namespace, name, scope)
    if found is None:
        raise HTTPException(status_code=404, detail="No Helm release with this name was found here")
    return found


@router.get("/logs", response_model=PodLogs)
async def logs(
    registry: Registry,
    user: CurrentUser,
    cluster_id: ClusterId,
    namespace: str,
    pod: str,
    container: str | None = None,
    tail: Annotated[int, Query(ge=1, le=resources.MAX_LOG_LINES)] = 500,
    previous: bool = False,
    since: Annotated[str | None, Query(pattern=SINCE)] = None,
) -> PodLogs:
    """`since`: the timestamp of the last line already shown; only newer lines come back."""
    check(user, "logs", cluster_id, namespace)
    api = _client(registry, cluster_id)
    return await _call(resources.pod_logs, api, namespace, pod, container, tail, previous, since)


@router.get("/logs/follow")
async def follow_logs(
    request: Request,
    registry: Registry,
    user: CurrentUser,
    cluster_id: ClusterId,
    namespace: Annotated[str, Query(min_length=1)],
    version: str = "v1",
    resource: str = "",
    name: str = "",
    group: str = "",
    selector: Annotated[str | None, Query(pattern=tail.SELECTOR)] = None,
    container: Annotated[str | None, Query(max_length=253)] = None,
    lines: Annotated[int, Query(ge=0, le=tail.MAX_TAIL)] = 50,
) -> EventSourceResponse:
    """Server-sent events: the logs of every pod of a workload, or of a label selector, as one
    stream in time order. Name a workload (group, version, resource, name) or give `selector`."""
    check(user, "logs", cluster_id, namespace)
    api = _client(registry, cluster_id)
    target = tail.Target(
        namespace=namespace,
        group=group,
        version=version,
        resource=resource,
        name=name,
        selector=(selector or "").strip(),
        container=container or None,
    )
    try:
        resource_path("", "v1", "pods", namespace)
        if not target.selector:
            if (group, resource) not in resources.SELECTS_PODS or not name:
                raise InvalidPathError("Name a workload that runs pods, or give a label selector")
            resource_path(group, version, resource, namespace, name)
    except InvalidPathError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    async def allowed() -> bool:
        return await _may_still(request, "logs", cluster_id, namespace)

    stream = tail.follow(api, target, lines, user.user_id, request.is_disconnected, allowed)
    return EventSourceResponse(stream, ping=15)


async def _may_still(
    request: Request, permission: Permission, cluster_id: str, namespace: str | None
) -> bool:
    """Whether the caller of a stream that stays open would be let in now. The session or
    token is looked up again, so a sign-out, a removed user, a revoked token and a changed
    role or project all count."""
    try:
        async with get_sessionmaker()() as session:
            user = await current_principal(request, session)
    except HTTPException:
        return False
    return user.access.can(permission, cluster_id, namespace)


@router.get("/pods", response_model=list[WorkloadPod])
async def pods_of(
    registry: Registry,
    user: CurrentUser,
    cluster_id: ClusterId,
    version: str,
    resource: str,
    namespace: str,
    name: str,
    group: str = "",  # empty for the core group (Services); clients omit empty parameters
) -> list[WorkloadPod]:
    """The pods of a workload or Service, to read their logs from its own panel."""
    check(user, "read", cluster_id, namespace)
    api = _client(registry, cluster_id)
    return await _call(resources.workload_pods, api, group, version, resource, namespace, name)


# Longer than one slow read, shorter than anyone waits in front of a confirmation.
IMPACT_SECONDS = 8.0


@router.get("/impact", response_model=impact.Impact)
async def change_impact(
    registry: Registry,
    user: CurrentUser,
    query: Annotated[impact.ImpactQuery, Query()],
) -> impact.Impact:
    """What depends on an object, for the confirmation of a change to it. It changes nothing, and
    a check that fails answers `checked: false` instead of an error, so it never blocks anyone."""
    cluster_wide = query.key in impact.CLUSTER_WIDE
    if cluster_wide and query.namespace:
        raise HTTPException(status_code=422, detail="This kind has no namespace")
    check(user, "read", query.cluster_id, query.namespace or None)
    try:
        resource_path(query.group, query.version, query.resource, query.namespace, query.name)
    except InvalidPathError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    api = _client(registry, query.cluster_id)

    def readable(namespace: str | None) -> bool:
        return user.access.can("read", query.cluster_id, namespace)

    work = asyncio.to_thread(impact.analyse, api, query, readable)
    try:
        return await asyncio.wait_for(work, IMPACT_SECONDS)
    except TimeoutError:
        return impact.Impact(checked=False, error="The cluster took too long to answer")


class ApplyIn(BaseModel):
    cluster_id: str
    yaml: str
    namespace: str | None = None
    # The object being edited; None creates a new one.
    existing: str | None = None
    dry_run: bool = True
    confirm: str | None = None


@router.post("/apply", response_model=edit.ApplyResult)
async def apply_yaml(
    body: ApplyIn,
    registry: Registry,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> edit.ApplyResult:
    """Edit an object or create one from YAML. A dry run validates first and changes nothing."""
    try:
        obj = edit.parse(body.yaml)
    except edit.EditError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    namespace = (obj.get("metadata") or {}).get("namespace") or body.namespace
    name = (obj.get("metadata") or {}).get("name") or "?"

    async def allow(permission: Permission, where: str | None) -> None:
        await allow_change(
            session,
            registry,
            user,
            body.cluster_id,
            where,
            body.confirm,
            "k8s.edit" if body.existing else "k8s.create",
            f"{str(obj.get('kind', 'object')).lower()}/{name}",
            permission=permission,
            applied=obj,
        )

    await allow("edit", namespace)
    api = _client(registry, body.cluster_id)
    try:
        kinds = [k for c in await discover(body.cluster_id, api) for k in c.kinds]
        kind = edit.kind_of(obj, kinds)
    except edit.EditError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=describe_error(exc)) from exc
    if not kind.namespaced and namespace:
        # The YAML names a namespace the object does not live in: it needs the whole cluster.
        namespace = None
        await allow("edit", None)
    if kind.namespaced and not namespace:
        # Where it will really go (edit.apply): the rules are asked about that namespace.
        namespace = edit.FALLBACK_NAMESPACE
        await allow("edit", namespace)
    if (kind.group, kind.resource) == ("", "nodes"):
        await allow("drain", None)  # a taint or "unschedulable" in YAML does what these do
    target = f"{kind.resource}/{obj['metadata']['name']}"
    action = "k8s.edit" if body.existing else "k8s.create"
    try:
        result = await _call(edit.apply, api, kind, obj, namespace, body.existing, body.dry_run)
    except edit.EditError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HTTPException as exc:
        if not body.dry_run:
            await audit.record(
                session,
                user.username,
                action,
                target=target,
                cluster_id=body.cluster_id,
                namespace=namespace,
                detail=str(exc.detail),
                ok=False,
            )
        if exc.status_code == 502 and "409" in str(exc.detail):
            raise HTTPException(
                status_code=409, detail="It changed since you opened it. Reload and edit again"
            ) from exc
        raise
    if not body.dry_run:
        await audit.record(
            session,
            user.username,
            action,
            target=target,
            cluster_id=body.cluster_id,
            namespace=result.namespace,
        )
    return result


class CheckIn(BaseModel):
    cluster_id: str = Field(min_length=1)
    namespace: str | None = None
    yaml: str = Field(min_length=1, max_length=edit.MAX_YAML_BYTES)
    before: str | None = Field(default=None, max_length=edit.MAX_YAML_BYTES)  # what it replaces


@router.post("/check", response_model=manifest_checks.ManifestCheck)
async def check_yaml(body: CheckIn, user: CurrentUser) -> manifest_checks.ManifestCheck:
    """Security problems in the YAML of an edit, before it is applied. Advice only: it neither
    changes nor blocks anything."""
    try:
        obj = edit.parse(body.yaml)
    except edit.EditError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    namespace = (obj.get("metadata") or {}).get("namespace") or body.namespace
    check(user, "edit", body.cluster_id, str(namespace) if namespace else None)
    if obj.get("kind") == "Secret":
        raise HTTPException(status_code=422, detail="Secrets are never sent to a scanner")
    if not _checks.allow(user.username):
        raise HTTPException(status_code=429, detail="That was many checks in a row. Wait a minute")
    try:
        return await manifest_checks.run(body.yaml, body.before)
    except manifest_checks.CheckError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/files", response_model=shell.Listing)
async def list_files(
    registry: Registry,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    cluster_id: ClusterId,
    namespace: str,
    pod: str,
    container: str,
    path: str = "/",
    confirm: str | None = None,
) -> shell.Listing:
    """Browse a container's files, behind the same gate as a change."""
    await allow_change(
        session,
        registry,
        user,
        cluster_id,
        namespace,
        confirm,
        "k8s.files",
        f"pods/{pod}:{path}",
        permission="files",
    )
    api = _client(registry, cluster_id)
    try:
        return await _call(shell.list_dir, api, namespace, pod, container, path)
    except shell.ShellError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/files/download")
async def download_file(
    registry: Registry,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    cluster_id: ClusterId,
    namespace: str,
    pod: str,
    container: str,
    path: str,
    confirm: str | None = None,
) -> Response:
    target = f"pods/{pod}:{path}"
    await allow_change(
        session,
        registry,
        user,
        cluster_id,
        namespace,
        confirm,
        "k8s.download",
        target,
        permission="files",
    )
    api = _client(registry, cluster_id)
    try:
        data = await _call(shell.read_file, api, namespace, pod, container, path)
    except shell.ShellError as exc:
        await audit.record(
            session,
            user.username,
            "k8s.download",
            target=target,
            cluster_id=cluster_id,
            namespace=namespace,
            detail=str(exc),
            ok=False,
        )
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await audit.record(
        session,
        user.username,
        "k8s.download",
        target=target,
        cluster_id=cluster_id,
        namespace=namespace,
    )
    filename = path.rstrip("/").rsplit("/", 1)[-1] or "file"
    return Response(
        data,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/actions", response_model=ActionResult)
async def run_action(
    body: Action,
    registry: Registry,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ActionResult:
    if body.action in actions.ON_NODES:
        body.namespace = None  # or a namespace's editor could name theirs and drain a node
    await allow_change(
        session,
        registry,
        user,
        body.cluster_id,
        body.namespace,
        body.confirm,
        f"k8s.{body.action}",
        f"{body.resource}/{body.name}",
        permission=actions.PERMISSIONS[body.action],
    )
    try:
        actions.validate(body)
    except actions.UnsupportedActionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    api = _client(registry, body.cluster_id)
    target = f"{body.resource}/{body.name}"
    try:
        message = await _call(actions.run, api, body)
    except HTTPException as exc:
        await audit.record(
            session,
            user.username,
            f"k8s.{body.action}",
            target=target,
            cluster_id=body.cluster_id,
            namespace=body.namespace,
            detail=str(exc.detail),
            ok=False,
        )
        raise
    await audit.record(
        session,
        user.username,
        f"k8s.{body.action}",
        target=target,
        cluster_id=body.cluster_id,
        namespace=body.namespace,
        detail=actions.describe(body) or None,
    )
    return ActionResult(ok=True, message=message)
