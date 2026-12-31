"""GitOps awareness (/api/v1/gitops, ADR 0050): what Argo CD and Flux deliver, within the
caller's access.

An app's own object lives in the tool's namespace, which most members may not read. What it says
about a member's namespaces is theirs to see all the same: an app is listed for whoever may read
its namespace or one it delivers to, with only the objects they may read.
"""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from pydantic import BaseModel

from kubeiq.auth.deps import CurrentUser, Principal, check, org_of
from kubeiq.clusters import kube
from kubeiq.clusters.base import ClusterNotFoundError
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.registry import ClusterRegistry, get_registry
from kubeiq.gitops import service
from kubeiq.gitops.models import App, Owner, State, Tool

router = APIRouter(prefix="/gitops", tags=["gitops"])

Registry = Annotated[ClusterRegistry, Depends(get_registry)]
ClusterId = Annotated[str, Query(min_length=1, max_length=255)]
Name = Annotated[str, Query(min_length=1, max_length=253, pattern=r"^[A-Za-z0-9._:@-]+$")]
Namespace = Annotated[str, Query(max_length=63, pattern=r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")]

# Kinds whose labels are read to find their owner, when no app lists them.
_PATHS: dict[str, tuple[str, str, str]] = {
    "Deployment": ("apps", "v1", "deployments"),
    "StatefulSet": ("apps", "v1", "statefulsets"),
    "DaemonSet": ("apps", "v1", "daemonsets"),
    "Service": ("", "v1", "services"),
    "ConfigMap": ("", "v1", "configmaps"),
    "Ingress": ("networking.k8s.io", "v1", "ingresses"),
    "Job": ("batch", "v1", "jobs"),
    "CronJob": ("batch", "v1", "cronjobs"),
}


class AppList(BaseModel):
    tools: list[Tool]
    forbidden: list[Tool]
    apps: list[App]


def _client(registry: ClusterRegistry, cluster_id: str) -> ApiClient:
    try:
        return registry.api_client(cluster_id)
    except ClusterNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def visible(user: Principal, cluster_id: str, app: App) -> App | None:
    """The app as this user may see it, or None when nothing of it is theirs."""
    if user.access.can("read", cluster_id, None):
        return app
    can = user.access.can
    mine = [r for r in app.resources if r.namespace and can("read", cluster_id, r.namespace)]
    own = can("read", cluster_id, app.namespace)
    target = app.target_namespace
    if not (mine or own or (target and can("read", cluster_id, target))):
        return None
    return app.model_copy(
        update={
            "resources": mine,
            "resources_cut": app.resources_cut or len(mine) < len(app.resources),
        }
    )


def filter_state(user: Principal, cluster_id: str, state: State, namespace: str | None) -> AppList:
    apps = []
    for app in state.apps:
        seen = visible(user, cluster_id, app)
        if seen is None:
            continue
        if namespace and not (
            seen.namespace == namespace
            or seen.target_namespace == namespace
            or any(r.namespace == namespace for r in seen.resources)
        ):
            continue
        apps.append(seen)
    return AppList(tools=state.tools, forbidden=state.forbidden, apps=apps)


@router.get("/apps", response_model=AppList)
async def apps(
    registry: Registry,
    user: CurrentUser,
    cluster_id: ClusterId,
    namespace: Namespace | None = None,
    fresh: bool = False,
) -> AppList:
    """Argo CD Applications and Flux Kustomizations and HelmReleases, with sync, health, what
    differs from Git and the revision the cluster holds."""
    if namespace:
        check(user, "read", cluster_id, namespace)
    elif not user.access.namespaces(cluster_id) and user.access.namespaces(cluster_id) is not None:
        raise HTTPException(status_code=403, detail="Your projects do not include this cluster")
    api = _client(registry, cluster_id)
    try:
        state = await service.state_of(cluster_id, api, fresh, org_of(user))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=describe_error(exc)) from exc
    return filter_state(user, cluster_id, state, namespace or None)


@router.get("/owner", response_model=Owner | None)
async def owner(
    registry: Registry,
    user: CurrentUser,
    cluster_id: ClusterId,
    kind: Annotated[str, Query(min_length=1, max_length=63, pattern=r"^[A-Za-z]+$")],
    name: Name,
    namespace: Namespace | None = None,
) -> Owner | None:
    """The app that manages one object, or nothing. An app that is not believed about it (it
    is outside the cluster's trusted GitOps namespaces, or only a label on the object names it)
    is shown to those who may read the app itself."""
    check(user, "read", cluster_id, namespace or None)
    api = _client(registry, cluster_id)
    try:
        state = await service.state_of(cluster_id, api, org_id=org_of(user))
        found = service.owner_in(state, kind, namespace or None, name)
        # Also when the app that lists it is not believed: the tool's own label may name the
        # one that is, when that one's list was cut.
        believed = found is not None and found.trusted and found.verified
        if not believed and kind in _PATHS and namespace and state.apps:
            labels, annotations = await _labels(api, kind, namespace, name)
            found = service.owner_in(state, kind, namespace, name, labels, annotations) or found
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=describe_error(exc)) from exc
    return service.shown(
        found, bool(found and user.access.can("read", cluster_id, found.namespace))
    )


async def _labels(
    api: ApiClient, kind: str, namespace: str, name: str
) -> tuple[dict[str, str], dict[str, str]]:
    group, version, resource = _PATHS[kind]
    try:
        path = kube.resource_path(group, version, resource, namespace, name)
    except kube.InvalidPathError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        item = await asyncio.to_thread(kube.request, api, "GET", path, accept=kube.METADATA_ONLY)
    except ApiException as exc:
        if exc.status == 404:
            return {}, {}
        raise
    meta = (item or {}).get("metadata") or {}
    return dict(meta.get("labels") or {}), dict(meta.get("annotations") or {})
