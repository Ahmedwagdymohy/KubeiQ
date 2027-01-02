"""Reads Argo CD Applications and Flux Kustomizations and HelmReleases (ADR 0050).

Plain reads of their objects' spec and status with KubeiQ's own role: nothing is asked of Argo CD's
or Flux's servers, and none of their code runs here. Only named fields are taken: an Application
can hold Helm values, which may be secret, and they are never read into an answer.

Everything here blocks: call it from a thread.
"""

import re
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from loguru import logger

from kubeiq.core.k8s import METADATA_LIST, get_json
from kubeiq.gitops.models import (
    App,
    Delivery,
    Health,
    Resource,
    Source,
    SourceKind,
    State,
    Sync,
    Tool,
)
from kubeiq.security.redaction import redact

MAX_APPS = 500  # per kind
MAX_RESOURCES = 300  # per app
MAX_HISTORY = 10
MAX_MESSAGE = 400
PAGE = 250

ARGO_APPS = "/apis/argoproj.io/v1alpha1/applications"
FLUX_KUSTOMIZATIONS = "/apis/kustomize.toolkit.fluxcd.io/v1/kustomizations"
# Newest first: a cluster serves the versions its Flux knows.
FLUX_HELM_RELEASES = (
    "/apis/helm.toolkit.fluxcd.io/v2/helmreleases",
    "/apis/helm.toolkit.fluxcd.io/v2beta2/helmreleases",
)
FLUX_SOURCES = {
    "GitRepository": "/apis/source.toolkit.fluxcd.io/v1/gitrepositories",
    "OCIRepository": "/apis/source.toolkit.fluxcd.io/v1/ocirepositories",
    "HelmRepository": "/apis/source.toolkit.fluxcd.io/v1/helmrepositories",
}
_SOURCE_KINDS: dict[str, SourceKind] = {
    "GitRepository": "git",
    "OCIRepository": "oci",
    "HelmRepository": "helm",
    "Bucket": "bucket",
}

_ARGO_SYNC: dict[str, Sync] = {"Synced": "synced", "OutOfSync": "out_of_sync"}
_ARGO_HEALTH: dict[str, Health] = {
    "Healthy": "healthy",
    "Progressing": "progressing",
    "Degraded": "degraded",
    "Suspended": "suspended",
    "Missing": "missing",
}
_SHA = re.compile(r"(?:sha1|sha256):([0-9a-f]{7,64})\b")
_COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


class _MissingError(Exception):
    """The cluster does not have this kind: the tool is not installed."""


class _ForbiddenError(Exception):
    pass


def parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def clean_repo(value: Any) -> str | None:
    """A repository's address without a user name or password in it."""
    if not isinstance(value, str) or not value.strip():
        return None
    url: str = value.strip()[:500]
    if "://" not in url:  # git@github.com:org/repo.git
        return url
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.port:
            host += f":{parts.port}"
        return str(urlunsplit((parts.scheme, host, parts.path, "", "")))
    except ValueError:
        return None


def commit_of(revision: Any) -> str | None:
    """The commit in a revision: Argo CD gives the id, Flux ``main@sha1:<id>``."""
    if not isinstance(revision, str):
        return None
    if found := _SHA.search(revision):
        return found.group(1)
    return revision if _COMMIT.fullmatch(revision) else None


def _text(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return " ".join(value.split())[:MAX_MESSAGE]


def _message(value: Any) -> str | None:
    """What a tool says went wrong. A failed fetch can quote an address with a password in it,
    so it is redacted before anyone sees it."""
    text = _text(value)
    return redact(text)[:MAX_MESSAGE] if text else None


def _list(api: ApiClient, path: str, most: int = MAX_APPS) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    token = ""
    while len(items) < most:
        query = [("limit", str(PAGE))] + ([("continue", token)] if token else [])
        try:
            page = get_json(api, path, query)
        except ApiException as exc:
            if exc.status == 404:
                raise _MissingError from exc
            if exc.status in (401, 403):
                raise _ForbiddenError from exc
            raise
        items += [i for i in page.get("items") or [] if isinstance(i, dict)]
        token = (page.get("metadata") or {}).get("continue") or ""
        if not token:
            break
    return items[:most]


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


# --- Argo CD ---------------------------------------------------------------------------------


def _argo_source(spec: dict[str, Any]) -> Source:
    raw = _dict(spec.get("source")) or next(iter(_dicts(spec.get("sources"))), {})
    chart = raw.get("chart") if isinstance(raw.get("chart"), str) else None
    files = _dict(raw.get("helm")).get("valueFiles")
    return Source(
        kind="helm" if chart else ("git" if raw.get("repoURL") else "unknown"),
        repo=clean_repo(raw.get("repoURL")),
        path=_text(raw.get("path")),
        target=_text(raw.get("targetRevision")),
        chart=chart,
        values_files=[f for f in files if isinstance(f, str)][:10]
        if isinstance(files, list)
        else [],
    )


def _argo_revision(holder: dict[str, Any]) -> str | None:
    """With several sources Argo CD lists a revision for each; the first is the app's own."""
    revision = holder.get("revision")
    if isinstance(revision, str) and revision:
        return revision[:100]
    several = holder.get("revisions")
    if isinstance(several, list) and several and isinstance(several[0], str):
        return several[0][:100]
    return None


def argo_app(item: dict[str, Any]) -> App | None:
    meta, spec, status = (
        _dict(item.get("metadata")),
        _dict(item.get("spec")),
        _dict(item.get("status")),
    )
    name, namespace = meta.get("name"), meta.get("namespace")
    if not isinstance(name, str) or not isinstance(namespace, str):
        return None
    sync_status, health_status = _dict(status.get("sync")), _dict(status.get("health"))
    operation = _dict(status.get("operationState"))
    sync: Sync = _ARGO_SYNC.get(str(sync_status.get("status")), "unknown")
    message = _message(health_status.get("message"))
    phase = operation.get("phase")
    if phase == "Running":
        sync = "progressing"
    elif phase in ("Failed", "Error") and sync != "synced":
        sync = "failed"
        message = _message(operation.get("message")) or message
    if message is None:
        problems = [c for c in _dicts(status.get("conditions")) if "Error" in str(c.get("type"))]
        message = _message(problems[0].get("message")) if problems else None
    listed = _dicts(status.get("resources"))
    resources = [
        Resource(
            kind=str(r.get("kind") or ""),
            namespace=r.get("namespace") if isinstance(r.get("namespace"), str) else None,
            name=str(r.get("name") or ""),
            group=str(r.get("group") or ""),
            sync=_ARGO_SYNC.get(str(r.get("status")), "unknown"),
            health=_ARGO_HEALTH.get(str(_dict(r.get("health")).get("status"))),
            message=_message(_dict(r.get("health")).get("message")),
        )
        for r in listed[:MAX_RESOURCES]
        if r.get("kind") and r.get("name")
    ]
    history = []
    for entry in reversed(_dicts(status.get("history"))[-MAX_HISTORY:]):
        at, revision = parse_time(entry.get("deployedAt")), _argo_revision(entry)
        if at and revision:
            history.append(
                Delivery(revision=revision, at=at, started=parse_time(entry.get("deployStartedAt")))
            )
    destination = _dict(spec.get("destination"))
    return App(
        tool="argocd",
        kind="Application",
        namespace=namespace,
        name=name,
        sync=sync,
        health=_ARGO_HEALTH.get(str(health_status.get("status")), "unknown"),
        message=message,
        source=_argo_source(spec),
        revision=_argo_revision(sync_status),
        wanted=_argo_revision(_dict(operation.get("syncResult"))) if sync == "failed" else None,
        synced_at=parse_time(operation.get("finishedAt")) or (history[0].at if history else None),
        target_namespace=_text(destination.get("namespace")),
        resources=resources,
        resources_cut=len(listed) > MAX_RESOURCES,
        history=history,
    )


# --- Flux ------------------------------------------------------------------------------------


def _ready(status: dict[str, Any]) -> dict[str, Any]:
    return next((c for c in _dicts(status.get("conditions")) if c.get("type") == "Ready"), {})


def _flux_state(spec: dict[str, Any], status: dict[str, Any]) -> tuple[Sync, Health, str | None]:
    """Flux has one condition for both questions: Ready says the last revision was applied and
    what it made is healthy. A failure is told apart by its reason."""
    if spec.get("suspend") is True:
        return "suspended", "suspended", None
    ready = _ready(status)
    state, reason = ready.get("status"), str(ready.get("reason") or "")
    message = _message(ready.get("message"))
    if state == "True":
        return "synced", "healthy", None
    if state == "Unknown" or reason in ("Progressing", "DependencyNotReady"):
        return "progressing", "progressing", message
    if state == "False":
        if reason in ("HealthCheckFailed", "TestFailed"):
            return "synced", "degraded", message
        broke = reason in ("InstallFailed", "UpgradeFailed", "RollbackFailed")
        return "failed", "degraded" if broke else "unknown", message
    return "unknown", "unknown", message


def _inventory(status: dict[str, Any]) -> tuple[list[Resource], bool]:
    """A Kustomization lists what it applied as ``<namespace>_<name>_<group>_<kind>``."""
    entries = _dicts(_dict(status.get("inventory")).get("entries"))
    found = []
    for entry in entries[:MAX_RESOURCES]:
        parts = str(entry.get("id") or "").split("_")
        if len(parts) != 4 or not parts[1] or not parts[3]:
            continue
        namespace, name, group, kind = parts
        found.append(
            Resource(kind=kind, namespace=namespace or None, name=name, group=group, sync="synced")
        )
    return found, len(entries) > MAX_RESOURCES


def _flux_history(status: dict[str, Any]) -> list[Delivery]:
    """Newer versions of Flux keep the last few reconciliations of a Kustomization."""
    found = []
    for entry in _dicts(status.get("history"))[:MAX_HISTORY]:
        if entry.get("lastReconciledStatus") not in (None, "ReconciliationSucceeded"):
            continue
        revision = _dict(entry.get("metadata")).get("revision")
        at = parse_time(entry.get("firstReconciled"))
        if isinstance(revision, str) and at:
            found.append(Delivery(revision=revision[:100], at=at))
    return sorted(found, key=lambda d: d.at, reverse=True)


def _flux_source(
    ref: dict[str, Any], namespace: str, sources: dict[tuple[str, str, str], dict[str, Any]]
) -> Source:
    kind = str(ref.get("kind") or "")
    key = (kind, str(ref.get("namespace") or namespace), str(ref.get("name") or ""))
    spec = _dict(sources.get(key, {}).get("spec"))
    wanted = _dict(spec.get("ref"))
    target = next(
        (
            wanted[k]
            for k in ("branch", "tag", "semver", "commit")
            if isinstance(wanted.get(k), str)
        ),
        None,
    )
    return Source(
        kind=_SOURCE_KINDS.get(kind, "unknown"),
        repo=clean_repo(spec.get("url")),
        target=_text(target),
        namespace=key[1] if key[2] else None,
    )


def kustomization(
    item: dict[str, Any], sources: dict[tuple[str, str, str], dict[str, Any]]
) -> App | None:
    meta, spec, status = (
        _dict(item.get("metadata")),
        _dict(item.get("spec")),
        _dict(item.get("status")),
    )
    name, namespace = meta.get("name"), meta.get("namespace")
    if not isinstance(name, str) or not isinstance(namespace, str):
        return None
    sync, health, message = _flux_state(spec, status)
    source = _flux_source(_dict(spec.get("sourceRef")), namespace, sources)
    source.path = _text(spec.get("path"))
    applied, attempted = status.get("lastAppliedRevision"), status.get("lastAttemptedRevision")
    resources, cut = _inventory(status)
    history = _flux_history(status)
    return App(
        tool="flux",
        kind="Kustomization",
        namespace=namespace,
        name=name,
        sync=sync,
        health=health,
        message=message,
        source=source,
        revision=_text(applied),
        wanted=_text(attempted) if attempted and attempted != applied else None,
        synced_at=history[0].at if history else None,
        target_namespace=_text(spec.get("targetNamespace")),
        resources=resources,
        resources_cut=cut,
        history=history,
    )


def helm_release(
    item: dict[str, Any], sources: dict[tuple[str, str, str], dict[str, Any]]
) -> App | None:
    meta, spec, status = (
        _dict(item.get("metadata")),
        _dict(item.get("spec")),
        _dict(item.get("status")),
    )
    name, namespace = meta.get("name"), meta.get("namespace")
    if not isinstance(name, str) or not isinstance(namespace, str):
        return None
    sync, health, message = _flux_state(spec, status)
    chart = _dict(_dict(spec.get("chart")).get("spec"))
    source = _flux_source(
        _dict(chart.get("sourceRef")) or _dict(spec.get("chartRef")), namespace, sources
    )
    source.chart = _text(chart.get("chart"))
    source.target = _text(chart.get("version")) or source.target
    if source.kind == "git":
        source.path = source.chart
    history = []
    for entry in _dicts(status.get("history"))[:MAX_HISTORY]:
        at, version = parse_time(entry.get("lastDeployed")), entry.get("chartVersion")
        if (
            at
            and isinstance(version, str)
            and entry.get("status") in (None, "deployed", "superseded")
        ):
            started = parse_time(entry.get("firstDeployed"))
            history.append(Delivery(revision=version[:100], at=at, started=started))
    history.sort(key=lambda d: d.at, reverse=True)
    attempted = status.get("lastAttemptedRevision")
    current = history[0].revision if history else None
    # Newer versions of Flux list what a release made, as a Kustomization does.
    resources, cut = _inventory(status)
    return App(
        tool="flux",
        kind="HelmRelease",
        namespace=namespace,
        name=name,
        sync=sync,
        health=health,
        message=message,
        source=source,
        revision=current,
        wanted=_text(attempted)
        if attempted and attempted != current and sync == "failed"
        else None,
        synced_at=history[0].at if history else None,
        target_namespace=_text(spec.get("targetNamespace")) or namespace,
        resources=resources,
        resources_cut=cut,
        history=history,
    )


def _flux_sources(api: ApiClient) -> dict[tuple[str, str, str], dict[str, Any]]:
    found: dict[tuple[str, str, str], dict[str, Any]] = {}
    for kind, path in FLUX_SOURCES.items():
        try:
            items = _list(api, path)
        except (_MissingError, _ForbiddenError):
            continue
        for item in items:
            meta = _dict(item.get("metadata"))
            found[(kind, str(meta.get("namespace")), str(meta.get("name")))] = item
    return found


_RELEASE_NAME = "helm.toolkit.fluxcd.io/name"
_RELEASE_NAMESPACE = "helm.toolkit.fluxcd.io/namespace"
_WORKLOADS = {"deployments": "Deployment", "statefulsets": "StatefulSet", "daemonsets": "DaemonSet"}


def release_delivers_to(app: App, namespace: Any) -> bool:
    """A label naming a release is only believed on an object where that release installs:
    anyone who may edit an object can write a label on it."""
    return isinstance(namespace, str) and namespace in (app.target_namespace, app.namespace)


def _release_workloads(api: ApiClient, releases: list[App]) -> None:
    """An older HelmRelease does not list what it made; its workloads carry its name as labels.
    A release that has its own list keeps it: that is what Flux wrote, not what an object
    claims."""
    by_name = {(a.namespace, a.name): a for a in releases if not a.resources}
    if not by_name:
        return
    for resource, kind in _WORKLOADS.items():
        try:
            items = get_json(
                api,
                f"/apis/apps/v1/{resource}",
                [("labelSelector", _RELEASE_NAME), ("limit", "1000")],
                METADATA_LIST,
            ).get("items")
        except Exception as exc:
            logger.debug("GitOps: {} of releases not read: {}", resource, type(exc).__name__)
            continue
        for item in _dicts(items):
            meta = _dict(item.get("metadata"))
            labels = _dict(meta.get("labels"))
            key = (str(labels.get(_RELEASE_NAMESPACE)), str(labels.get(_RELEASE_NAME)))
            app = by_name.get(key)
            if app is None or not meta.get("name"):
                continue
            if not release_delivers_to(app, meta.get("namespace")):
                continue
            if len(app.resources) >= MAX_RESOURCES:
                app.resources_cut = True
                continue
            app.resources.append(
                Resource(
                    kind=kind,
                    namespace=meta.get("namespace"),
                    name=str(meta["name"]),
                    group="apps",
                    sync="synced",
                )
            )


def read(api: ApiClient) -> State:
    """What Argo CD and Flux deliver to this cluster. A tool that is not installed is simply not
    in the answer; any other failure of one read leaves the rest standing."""
    state = State()

    def attempt(tool: Tool, paths: tuple[str, ...]) -> list[dict[str, Any]] | None:
        for path in paths:
            try:
                items = _list(api, path)
            except _MissingError:
                continue
            except _ForbiddenError:
                if tool not in state.forbidden:
                    state.forbidden.append(tool)
                return None
            except Exception as exc:
                logger.debug("GitOps: {} not read: {}", path, type(exc).__name__)
                return None
            if tool not in state.tools:
                state.tools.append(tool)
            return items
        return None

    for item in attempt("argocd", (ARGO_APPS,)) or []:
        if app := argo_app(item):
            state.apps.append(app)
    kustomizations = attempt("flux", (FLUX_KUSTOMIZATIONS,))
    releases = attempt("flux", FLUX_HELM_RELEASES)
    if kustomizations or releases:
        sources = _flux_sources(api)
        state.apps += [a for i in kustomizations or [] if (a := kustomization(i, sources))]
        made = [a for i in releases or [] if (a := helm_release(i, sources))]
        if made:
            _release_workloads(api, made)
        state.apps += made
    state.apps.sort(key=lambda a: (a.namespace, a.name, a.kind))
    return state
