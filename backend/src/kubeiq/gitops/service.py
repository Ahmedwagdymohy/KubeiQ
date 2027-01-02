"""The GitOps state of a cluster, kept for a short while, and who manages an object.

Reading is three or four lists per cluster, so every screen that asks within the same half
minute gets one answer. That a tool is not installed is remembered for longer.
"""

import asyncio
import time
from collections.abc import Mapping
from dataclasses import dataclass, field

from kubernetes.client import ApiClient
from loguru import logger

from kubeiq.db.models import DEFAULT_ORG
from kubeiq.gitops import reading, trust
from kubeiq.gitops.models import App, Owner, Resource, State

FRESH_SECONDS = 30.0
EMPTY_SECONDS = 300.0  # no tool installed: that rarely changes
MAX_CLUSTERS = 200

ARGO_TRACKING = "argocd.argoproj.io/tracking-id"
FLUX_KUSTOMIZE = "kustomize.toolkit.fluxcd.io"
FLUX_HELM = "helm.toolkit.fluxcd.io"

PREFERRED = (
    "Another app also claims this object. KubeiQ goes by the one in the GitOps tool's namespace"
)
SEVERAL = "More than one app claims this object"

_Key = tuple[str, str | None, str]


@dataclass
class _Entry:
    state: State
    at: float
    index: dict[_Key, App] = field(default_factory=dict)
    contested: dict[_Key, str] = field(default_factory=dict)


# Per organisation and cluster: one organisation never gets another's answer.
_cache: dict[tuple[str, str], _Entry] = {}
_locks: dict[tuple[str, str], asyncio.Lock] = {}


def forget(cluster_id: str | None = None) -> None:
    if cluster_id is None:
        _cache.clear()
    else:
        for key in [k for k in _cache if k[1] == cluster_id]:
            _cache.pop(key, None)


def _built(state: State, at: float = 0.0) -> _Entry:
    """Which app each object belongs to. Apps in the trusted namespaces come first, so an app
    that someone made elsewhere to claim an object never takes it from the one that delivers
    it."""
    entry = _Entry(state, at)
    trusted = set(state.trusted)
    for app in sorted(state.apps, key=lambda a: not trust.is_trusted(a, trusted)):
        for resource in app.resources:
            key = (resource.kind, resource.namespace, resource.name)
            # An app of apps lists its children; the child that delivers an object is its owner.
            first = entry.index.setdefault(key, app)
            if first is not app:
                mine, theirs = trust.is_trusted(first, trusted), trust.is_trusted(app, trusted)
                entry.contested[key] = PREFERRED if mine and not theirs else SEVERAL
    return entry


async def _trusted(cluster_id: str, org_id: str) -> list[str]:
    """The namespaces an admin trusts on this cluster. Without a database to ask, the tools' own:
    a Git connection asks again itself before it is used."""
    from kubeiq.db.session import get_sessionmaker

    try:
        async with get_sessionmaker()() as session:
            return await trust.namespaces(session, cluster_id, org_id)
    except Exception as exc:
        logger.warning("GitOps: trusted namespaces not read: {}", type(exc).__name__)
        return list(trust.DEFAULT_NAMESPACES)


async def state_of(
    cluster_id: str, api: ApiClient, fresh: bool = False, org_id: str = DEFAULT_ORG
) -> State:
    """Never raises for a tool that is missing; raises what the cluster raised otherwise."""
    return (await _entry(cluster_id, api, fresh, org_id)).state


async def _entry(
    cluster_id: str, api: ApiClient, fresh: bool = False, org_id: str = DEFAULT_ORG
) -> _Entry:
    now = time.monotonic()
    key = (org_id, cluster_id)
    entry = _cache.get(key)
    if entry and not fresh:
        keep = FRESH_SECONDS if entry.state.tools or entry.state.forbidden else EMPTY_SECONDS
        if now - entry.at < keep:
            return entry
    lock = _locks.setdefault(key, asyncio.Lock())
    async with lock:
        again = _cache.get(key)
        if again is not None and again is not entry:
            return again  # someone read it while this call waited
        state = await asyncio.to_thread(reading.read, api)
        state.trusted = await _trusted(cluster_id, org_id)
        if len(_cache) >= MAX_CLUSTERS:
            _cache.pop(next(iter(_cache)))
        entry = _cache[key] = _built(state, time.monotonic())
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


def _label_fits(app: App, namespace: str | None) -> bool:
    """Whether a label or annotation naming this app is believed. Anyone who may edit an object
    can write one, so it only counts where the app's own list cannot say otherwise (it has none,
    or it was cut) and the object is where the app installs."""
    if app.kind == "HelmRelease":
        return reading.release_delivers_to(app, namespace)
    if app.resources and not app.resources_cut:
        return False
    places = {app.target_namespace} | ({app.namespace} if app.kind == "Kustomization" else set())
    return namespace is not None and namespace in places


def _find(
    entry: _Entry,
    kind: str,
    namespace: str | None,
    name: str,
    labels: Mapping[str, str],
    annotations: Mapping[str, str],
) -> tuple[App, Resource | None, bool] | None:
    """The app, its entry for the object, and whether the app really delivers it."""
    listed: tuple[App, Resource | None, bool] | None = None
    if app := entry.index.get((kind, namespace, name)):
        mine = next(
            (r for r in app.resources if (r.kind, r.namespace, r.name) == (kind, namespace, name)),
            None,
        )
        listed = app, mine, True
        if trust.is_trusted(app, entry.state.trusted):
            return listed
    # An app that is not believed lists the object, or none does. The tool's own mark on the
    # object may name a believed app whose list was cut before it reached this object: that one
    # is the owner then, never the app someone made elsewhere to claim it.
    named = _marked(entry, namespace, labels, annotations)
    if listed is None:
        return named
    if named and named[2] and trust.is_trusted(named[0], entry.state.trusted):
        return named
    return listed


def _marked(
    entry: _Entry, namespace: str | None, labels: Mapping[str, str], annotations: Mapping[str, str]
) -> tuple[App, Resource | None, bool] | None:
    """What a tool wrote on the object itself, when the app it names exists."""
    for prefix, app_kind in ((FLUX_KUSTOMIZE, "Kustomization"), (FLUX_HELM, "HelmRelease")):
        app_name, app_ns = labels.get(f"{prefix}/name"), labels.get(f"{prefix}/namespace")
        if app_name and app_ns and (app := _named(entry, app_kind, app_ns, app_name)):
            return app, None, _label_fits(app, namespace)
    tracked = annotations.get(ARGO_TRACKING, "").partition(":")[0]
    if tracked:
        # "<app>" or "<namespace>_<app>" when Applications live in several namespaces.
        app_ns, _, app_name = tracked.rpartition("_")
        for app in entry.state.apps:
            if app.kind == "Application" and app.name == app_name:
                if not app_ns or app.namespace == app_ns:
                    return app, None, _label_fits(app, namespace)
    return None


def _as_entry(entry_or_state: "_Entry | State") -> _Entry:
    return entry_or_state if isinstance(entry_or_state, _Entry) else _built(entry_or_state)


def owner_in(
    entry_or_state: "_Entry | State",
    kind: str,
    namespace: str | None,
    name: str,
    labels: Mapping[str, str] | None = None,
    annotations: Mapping[str, str] | None = None,
) -> Owner | None:
    """The app that says it manages an object, with whether it is believed (``trusted`` and
    ``verified``). Pass the answer through ``shown`` before it reaches a person, and use
    ``delivering`` where the app's repository is acted on."""
    entry = _as_entry(entry_or_state)
    found = _find(entry, kind, namespace, name, labels or {}, annotations or {})
    if found is None:
        return None
    app, resource, verified = found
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
        source_namespace=app.source.namespace,
        trusted=trust.is_trusted(app, entry.state.trusted),
        verified=verified,
        # Named by the tool's mark while another app lists the object: say that one exists.
        note=entry.contested.get((kind, namespace, name))
        or (PREFERRED if resource is None and (kind, namespace, name) in entry.index else None),
    )


def shown(owner: Owner | None, reads_app: bool) -> Owner | None:
    """The owner as someone who may read the object may see it. An app that is not believed
    (it is outside the trusted namespaces, or only a label names it) is shown to those who may
    read the app itself: to anyone else, a label on an object would reveal the repository,
    folder and revision of an app that is not theirs."""
    if owner is None or (owner.trusted and owner.verified) or reads_app:
        return owner
    return None


def delivering(
    entry_or_state: "_Entry | State",
    kind: str,
    namespace: str | None,
    name: str,
    labels: Mapping[str, str] | None = None,
    annotations: Mapping[str, str] | None = None,
) -> App | None:
    """The app whose repository holds this object: one in a trusted namespace that really
    delivers it. The only owner that commits are read for, and that pull requests and comments
    are written for."""
    entry = _as_entry(entry_or_state)
    owner = owner_in(entry, kind, namespace, name, labels, annotations)
    if owner is None or not (owner.trusted and owner.verified):
        return None
    return app_of(entry.state, owner)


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
    org_id: str = DEFAULT_ORG,
) -> Owner | None:
    entry = await _entry(cluster_id, api, org_id=org_id)
    return owner_in(entry, kind, namespace, name, labels, annotations)
