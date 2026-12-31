"""The GitOps state of a cluster, kept for a short while, and who manages an object.

Reading is three or four lists per cluster, so every screen that asks within the same half
minute gets one answer. That a tool is not installed is remembered for longer.
"""

import asyncio
import time
from collections.abc import Mapping
from dataclasses import dataclass, field

from kubernetes.client import ApiClient

from kubeiq.gitops import reading
from kubeiq.gitops.models import App, Owner, Resource, State

FRESH_SECONDS = 30.0
EMPTY_SECONDS = 300.0  # no tool installed: that rarely changes
MAX_CLUSTERS = 200

ARGO_TRACKING = "argocd.argoproj.io/tracking-id"
FLUX_KUSTOMIZE = "kustomize.toolkit.fluxcd.io"
FLUX_HELM = "helm.toolkit.fluxcd.io"


@dataclass
class _Entry:
    state: State
    at: float
    index: dict[tuple[str, str | None, str], App] = field(default_factory=dict)


_cache: dict[str, _Entry] = {}
_locks: dict[str, asyncio.Lock] = {}


def forget(cluster_id: str | None = None) -> None:
    if cluster_id is None:
        _cache.clear()
    else:
        _cache.pop(cluster_id, None)


def _index(state: State) -> dict[tuple[str, str | None, str], App]:
    index: dict[tuple[str, str | None, str], App] = {}
    for app in state.apps:
        for resource in app.resources:
            # An app of apps lists its children; the child that delivers an object is its owner.
            index.setdefault((resource.kind, resource.namespace, resource.name), app)
    return index


async def state_of(cluster_id: str, api: ApiClient, fresh: bool = False) -> State:
    """Never raises for a tool that is missing; raises what the cluster raised otherwise."""
    return (await _entry(cluster_id, api, fresh)).state


async def _entry(cluster_id: str, api: ApiClient, fresh: bool = False) -> _Entry:
    now = time.monotonic()
    entry = _cache.get(cluster_id)
    if entry and not fresh:
        keep = FRESH_SECONDS if entry.state.tools or entry.state.forbidden else EMPTY_SECONDS
        if now - entry.at < keep:
            return entry
    lock = _locks.setdefault(cluster_id, asyncio.Lock())
    async with lock:
        again = _cache.get(cluster_id)
        if again is not None and again is not entry:
            return again  # someone read it while this call waited
        state = await asyncio.to_thread(reading.read, api)
        if len(_cache) >= MAX_CLUSTERS:
            _cache.pop(next(iter(_cache)))
        entry = _cache[cluster_id] = _Entry(state, time.monotonic(), _index(state))
        return entry


def _named(entry: _Entry, kind: str, namespace: str, name: str) -> App | None:
    return next(
        (
            a
            for a in entry.state.apps
            if a.kind == kind and a.namespace == namespace and a.name == name
        ),
        None,
    )


def _find(
    entry: _Entry,
    kind: str,
    namespace: str | None,
    name: str,
    labels: Mapping[str, str],
    annotations: Mapping[str, str],
) -> tuple[App, Resource | None] | None:
    if app := entry.index.get((kind, namespace, name)):
        mine = next(
            (r for r in app.resources if (r.kind, r.namespace, r.name) == (kind, namespace, name)),
            None,
        )
        return app, mine
    # What a tool wrote on the object itself. A label alone is only believed when the app it
    # names exists: anyone who may edit the object can write a label.
    for prefix, app_kind in ((FLUX_KUSTOMIZE, "Kustomization"), (FLUX_HELM, "HelmRelease")):
        app_name, app_ns = labels.get(f"{prefix}/name"), labels.get(f"{prefix}/namespace")
        if app_name and app_ns and (app := _named(entry, app_kind, app_ns, app_name)):
            return app, None
    tracked = annotations.get(ARGO_TRACKING, "").partition(":")[0]
    if tracked:
        # "<app>" or "<namespace>_<app>" when Applications live in several namespaces.
        app_ns, _, app_name = tracked.rpartition("_")
        for app in entry.state.apps:
            if app.kind == "Application" and app.name == app_name:
                if not app_ns or app.namespace == app_ns:
                    return app, None
    return None


def owner_in(
    entry_or_state: "_Entry | State",
    kind: str,
    namespace: str | None,
    name: str,
    labels: Mapping[str, str] | None = None,
    annotations: Mapping[str, str] | None = None,
) -> Owner | None:
    entry = (
        entry_or_state
        if isinstance(entry_or_state, _Entry)
        else _Entry(entry_or_state, 0.0, _index(entry_or_state))
    )
    found = _find(entry, kind, namespace, name, labels or {}, annotations or {})
    if found is None:
        return None
    app, resource = found
    return Owner(
        tool=app.tool,
        kind=app.kind,
        namespace=app.namespace,
        name=app.name,
        sync=app.sync,
        health=app.health,
        message=app.message,
        repo=app.source.repo,
        path=app.source.path,
        revision=app.revision,
        synced_at=app.synced_at,
        drifted=bool(resource and resource.sync == "out_of_sync"),
    )


def app_of(state: State, owner: Owner) -> App | None:
    return next(
        (
            a
            for a in state.apps
            if (a.kind, a.namespace, a.name) == (owner.kind, owner.namespace, owner.name)
        ),
        None,
    )


async def owner_of(
    cluster_id: str,
    api: ApiClient,
    kind: str,
    namespace: str | None,
    name: str,
    labels: Mapping[str, str] | None = None,
    annotations: Mapping[str, str] | None = None,
) -> Owner | None:
    entry = await _entry(cluster_id, api)
    return owner_in(entry, kind, namespace, name, labels, annotations)
