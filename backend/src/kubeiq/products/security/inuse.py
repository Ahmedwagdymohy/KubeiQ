"""Which vulnerable packages a workload really loads, from Kubescape's node agent (ADR 0071).

KubeiQ has no sensor of its own. When a cluster runs the Kubescape operator with its node agent,
that agent records what every container opens and runs, and Kubescape keeps, per workload, the
list of vulnerabilities in the packages that were loaded (its "filtered" vulnerability manifests).
KubeiQ reads those lists and marks each vulnerability of a scan: loaded, not loaded, or not known.

"Not loaded" is only said for a workload Kubescape has a finished list for. Everything else stays
"not known" and keeps its place in the ranking.
"""

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from pydantic import BaseModel

from kubeiq.clusters.kube import InvalidPathError, resource_path
from kubeiq.core.k8s import get_json
from kubeiq.products.security.models import SEVERITIES, Target, Vulnerability

GROUP = "spdx.softwarecomposition.kubescape.io"
PROFILES = "applicationprofiles"
MANIFESTS = "vulnerabilitymanifests"
PAGE = 500
MAX_MANIFESTS = 400  # read one by one: a list leaves their content out
MAX_MATCHES = 20000  # per manifest
_KIND = "kubescape.io/workload-kind"
_NAME = "kubescape.io/workload-name"
_NAMESPACE = "kubescape.io/workload-namespace"
_CONTEXT = "kubescape.io/context"
_STATUS = "kubescape.io/status"
_DONE = {"ready", "completed", "complete"}
_CLUSTER = re.compile(r"[^a-z0-9-]+")

State = Literal["not_installed", "recording", "ready", "unreadable"]


def ref(namespace: str | None, kind: str, name: str) -> str:
    """One workload, the same whether Trivy or Kubescape names it."""
    return f"{namespace or '-'}/{kind.lower()}/{name}"


@dataclass
class InUse:
    """What Kubescape knows, for one scan."""

    state: State = "not_installed"
    note: str | None = None
    profiled: set[str] = field(default_factory=set)  # workloads the agent has watched
    loaded: dict[str, set[str]] = field(default_factory=dict)  # workload -> CVE ids in use
    partial: int = 0  # workloads whose lists are unfinished, too long or not all read


class RuntimeUse(BaseModel):
    """The summary of a scan: how much of what was found is loaded at runtime."""

    state: State
    note: str | None = None
    profiled: int = 0  # workloads the node agent has watched
    workloads: int = 0  # workloads with a list of what is loaded
    loaded: int = 0  # vulnerabilities
    not_loaded: int = 0
    unknown: int = 0
    loaded_by_severity: dict[str, int] = {}


def _labels(item: dict[str, Any]) -> dict[str, str]:
    meta = item.get("metadata") or {}
    return {**(meta.get("annotations") or {}), **(meta.get("labels") or {})}


def _workload(item: dict[str, Any], own_namespace: bool = False) -> str | None:
    """The workload an object of Kubescape is about, from its labels.

    ``own_namespace``: the object is stored in its workload's namespace (an application profile),
    so a label that names another namespace is not believed. Vulnerability manifests are stored
    in Kubescape's own namespace, where only Kubescape writes: there the label is all there is."""
    labels = _labels(item)
    kind, name = labels.get(_KIND), labels.get(_NAME)
    if not kind or not name:
        return None
    namespace = labels.get(_NAMESPACE)
    if own_namespace:
        stored = (item.get("metadata") or {}).get("namespace")
        if stored and namespace and stored != namespace:
            return None
        namespace = namespace or stored
    return ref(namespace, kind, name)


def _done(item: dict[str, Any]) -> bool:
    return _labels(item).get(_STATUS, "").lower() in _DONE


def _not_unfinished(manifest: dict[str, Any]) -> bool:
    """A list that says it is unfinished (still learning, incomplete, too large) is not used.
    One that says nothing about itself counts only through its workload's finished profile."""
    said = _labels(manifest).get(_STATUS)
    return said is None or said.lower() in _DONE


def _list(api: ApiClient, version: str, resource: str) -> list[dict[str, Any]]:
    """Every object's metadata, in pages. Kubescape's storage leaves the content out of lists."""
    found: list[dict[str, Any]] = []
    token = ""
    while len(found) < 10 * PAGE:
        query = [("limit", str(PAGE))] + ([("continue", token)] if token else [])
        page = get_json(api, resource_path(GROUP, version, resource), query)
        found += page.get("items") or []
        token = (page.get("metadata") or {}).get("continue") or ""
        if not token:
            break
    return found


def cve_ids(manifest: dict[str, Any]) -> set[str] | None:
    """The vulnerability ids of one manifest (Grype's format, as Kubescape stores it). None when
    it holds more than KubeiQ reads: half a list cannot say what is *not* loaded."""
    payload = (manifest.get("spec") or {}).get("payload") or {}
    matches = payload.get("matches") or []
    if not isinstance(matches, list) or len(matches) > MAX_MATCHES:
        return None
    ids: set[str] = set()
    for match in matches:
        vulnerability = match.get("vulnerability") or {}
        if found := str(vulnerability.get("id") or ""):
            ids.add(found)
        # The same problem under its other names (a GHSA and its CVE).
        for related in match.get("relatedVulnerabilities") or []:
            if other := str(related.get("id") or ""):
                ids.add(other)
    return ids


def collect(api: ApiClient) -> InUse:
    """Read what Kubescape recorded. Never raises: a scan goes on without it."""
    try:
        groups = get_json(api, "/apis").get("groups") or []
        version = next(
            (g["preferredVersion"]["version"] for g in groups if g.get("name") == GROUP), None
        )
    except (ApiException, KeyError):
        return InUse(state="unreadable", note="KubeiQ could not see whether Kubescape is installed")
    if version is None:
        return InUse()
    found = InUse(state="recording")
    try:
        for profile in _list(api, version, PROFILES):
            if _done(profile) and (workload := _workload(profile, own_namespace=True)):
                found.profiled.add(workload)
        listed = [
            m for m in _list(api, version, MANIFESTS) if _labels(m).get(_CONTEXT) == "filtered"
        ]
        # A workload has one list per container. "Not loaded" needs all of them, finished, for a
        # workload the agent has finished watching. Anything less leaves the workload unknown.
        partial: set[str] = set()
        for position, item in enumerate(listed):
            meta = item.get("metadata") or {}
            workload = _workload(item)
            if workload is None or not meta.get("name"):
                continue
            if (
                position >= MAX_MANIFESTS
                or workload not in found.profiled
                or not _not_unfinished(item)
            ):
                partial.add(workload)
                continue
            path = resource_path(GROUP, version, MANIFESTS, meta.get("namespace"), meta["name"])
            full = get_json(api, path)
            ids = cve_ids(full) if _not_unfinished(full) else None
            if ids is None:
                partial.add(workload)
                continue
            found.loaded.setdefault(workload, set()).update(ids)
        for workload in partial:
            found.loaded.pop(workload, None)
        found.partial = len(partial)
    except InvalidPathError:
        return InUse(state="unreadable", note="Kubescape's results have names KubeiQ cannot read")
    except ApiException as exc:
        if exc.status in (401, 403):
            note = (
                "KubeiQ may not read Kubescape's results. Update KubeiQ's read-only role to "
                "include them"
            )
        else:
            note = "Kubescape's results could not be read"
        return InUse(state="unreadable", note=note)
    if found.loaded:
        found.state = "ready"
        if found.partial:
            found.note = (
                f"{found.partial} workloads have no finished list yet, or one too long to read. "
                "Their vulnerabilities stay not known"
            )
    else:
        found.note = (
            "The node agent is installed, but it has no list of loaded packages yet. It needs a "
            "learning period after a workload starts, and its relevancy feature must be on"
        )
    return found


def mark(vulnerabilities: list[Vulnerability], found: InUse) -> RuntimeUse:
    """Say for each vulnerability, per workload that runs the image, whether it is loaded."""
    usage = RuntimeUse(
        state=found.state,
        note=found.note,
        profiled=len(found.profiled),
        workloads=len(found.loaded),
    )
    by_severity: dict[str, int] = dict.fromkeys(SEVERITIES, 0)
    for v in vulnerabilities:
        for i, workload in enumerate(v.workloads):
            ids = found.loaded.get(ref(workload.namespace, workload.kind, workload.name))
            v.workloads[i] = workload.model_copy(
                update={"loaded": None if ids is None else v.id in ids}
            )
        v.loaded = overall(v.workloads)
        if v.loaded:
            usage.loaded += 1
            by_severity[v.severity] += 1
        elif v.loaded is False:
            usage.not_loaded += 1
        else:
            usage.unknown += 1
    usage.loaded_by_severity = by_severity if found.state == "ready" else {}
    return usage


def overall(workloads: list[Target]) -> bool | None:
    """Loaded when any workload loads it; not loaded only when every one is known not to."""
    marks = [w.loaded for w in workloads]
    if any(marks):
        return True
    return False if marks and all(m is False for m in marks) else None


def install_command(cluster: str) -> str:
    """How an admin adds the node agent. KubeiQ never installs it: it runs with host access."""
    name = _CLUSTER.sub("-", cluster.lower()).strip("-")[:63] or "cluster"
    return (
        "helm repo add kubescape https://kubescape.github.io/helm-charts/ && helm repo update && "
        "helm upgrade --install kubescape kubescape/kubescape-operator "
        "--namespace kubescape --create-namespace "
        f"--set clusterName={name} "
        "--set capabilities.runtimeObservability=enable "
        "--set capabilities.relevancy=enable "
        "--set capabilities.vulnerabilityScan=enable"
    )
