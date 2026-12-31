"""Find objects by name in every cluster the caller may read. Metadata only, live, bounded."""

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from typing import Any, Literal, NamedTuple

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from pydantic import BaseModel, Field

from kubeiq.auth.deps import Principal
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.kube import METADATA_LIST, request, resource_path
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.fleet.clusters import REQUEST_TIMEOUT, SLOW, Deadline, FleetCluster, ask_each

CLUSTER_SECONDS = 10.0
LIST_LIMIT = 5000  # objects read per kind and cluster; more is reported as "partial"
PER_CLUSTER = 100
MAX_HITS = 200
MAX_REQUESTS = 300  # per cluster and search; someone with very many namespaces picks one
CACHE_SECONDS = 20.0
FAILED_SECONDS = 5.0  # a list that failed is not asked again at once
_CACHE_ENTRIES = 2000


class Kind(NamedTuple):
    group: str
    version: str
    resource: str
    kind: str
    namespaced: bool = True


# What the search looks through. Every kind costs one request per cluster, so this is a list
# of the kinds people look for by name, not everything a cluster serves.
KINDS = [
    Kind("apps", "v1", "deployments", "Deployment"),
    Kind("apps", "v1", "statefulsets", "StatefulSet"),
    Kind("apps", "v1", "daemonsets", "DaemonSet"),
    Kind("batch", "v1", "cronjobs", "CronJob"),
    Kind("batch", "v1", "jobs", "Job"),
    Kind("", "v1", "pods", "Pod"),
    Kind("", "v1", "services", "Service"),
    Kind("networking.k8s.io", "v1", "ingresses", "Ingress"),
    Kind("", "v1", "configmaps", "ConfigMap"),
    Kind("", "v1", "secrets", "Secret"),
    Kind("", "v1", "persistentvolumeclaims", "PersistentVolumeClaim"),
    Kind("", "v1", "serviceaccounts", "ServiceAccount"),
    Kind("autoscaling", "v2", "horizontalpodautoscalers", "HorizontalPodAutoscaler"),
    Kind("networking.k8s.io", "v1", "networkpolicies", "NetworkPolicy"),
    Kind("", "v1", "namespaces", "Namespace", False),
    Kind("", "v1", "nodes", "Node", False),
    Kind("", "v1", "persistentvolumes", "PersistentVolume", False),
    Kind(
        "apiextensions.k8s.io", "v1", "customresourcedefinitions", "CustomResourceDefinition", False
    ),
]

_NAME = r"[A-Za-z0-9]([A-Za-z0-9._-]{0,61}[A-Za-z0-9])?"
_KEY = rf"([a-z0-9]([a-z0-9.-]{{0,251}}[a-z0-9])?/)?{_NAME}"
_LABEL = re.compile(rf"^{_KEY}(=({_NAME})?)?$")


class InvalidSearchError(ValueError):
    pass


def kinds_named(name: str | None) -> list[Kind]:
    """``deployment``, ``Deployments`` or ``deployments``: the kind asked for. None: all."""
    if not name:
        return KINDS
    wanted = name.strip().lower()
    found = [k for k in KINDS if wanted in (k.kind.lower(), k.resource, f"{k.kind.lower()}s")]
    if not found:
        raise InvalidSearchError(f"The search does not cover the kind {name!r}")
    return found


def selector(label: str | None) -> str:
    """``app=web`` or ``app``, several with commas, as a Kubernetes label selector."""
    parts = [p.strip() for p in (label or "").split(",") if p.strip()]
    for part in parts:
        if not _LABEL.fullmatch(part):
            raise InvalidSearchError(f"{part!r} is not a label. Write it as key=value, or key")
    return ",".join(parts)


class Hit(BaseModel):
    cluster_id: str
    cluster_name: str
    group: str
    version: str
    resource: str
    kind: str
    namespace: str | None
    name: str
    created: str | None = None


class ClusterAnswer(BaseModel):
    cluster_id: str
    name: str
    # partial: some of it is missing (too slow, too many objects, or a kind could not be read)
    state: Literal["ok", "partial", "failed"]
    error: str | None = None
    found: int = 0  # matches in this cluster, before any cut


class SearchResult(BaseModel):
    hits: list[Hit] = Field(default_factory=list)
    clusters: list[ClusterAnswer] = Field(default_factory=list)
    truncated: bool = False  # more matched than are listed


class Wanted(NamedTuple):
    text: str  # lower case; empty: every name
    kinds: list[Kind]
    namespace: str | None
    selector: str


Names = list[tuple[str | None, str, str | None]]  # namespace, name, created
Key = tuple[str, str, str]  # cluster, list path, label selector
_names: dict[Key, tuple[float, Names, bool]] = {}
_failed: dict[Key, tuple[float, Exception]] = {}
_reading: dict[Key, threading.Lock] = {}
_guard = threading.Lock()


def forget() -> None:
    _names.clear()
    _failed.clear()


def _known(key: Key) -> tuple[Names, bool] | None:
    """What was read at this path a moment ago. Raises what it answered when that was an error."""
    now = time.monotonic()
    cached = _names.get(key)
    if cached and now - cached[0] < CACHE_SECONDS:
        return cached[1], cached[2]
    failed = _failed.get(key)
    if failed and now - failed[0] < FAILED_SECONDS:
        raise failed[1]
    return None


def _names_at(cluster_id: str, api: ApiClient, path: str, labels: str) -> tuple[Names, bool]:
    """Every object at a list path, and whether there were more than the limit. Metadata only:
    this is the same request for a Secret as for anything else.

    Kept for a few seconds, and read once however many searches ask at the same moment: each
    letter typed is a search, and a cluster must not get the same list request for every one.
    """
    key = (cluster_id, path, labels)
    if (known := _known(key)) is not None:
        return known
    with _guard:
        reading = _reading.setdefault(key, threading.Lock())
    with reading:
        if (known := _known(key)) is not None:  # read while this call waited
            return known
        query: list[tuple[str, object]] = [("limit", LIST_LIMIT)]
        if labels:
            query.append(("labelSelector", labels))
        now = time.monotonic()
        try:
            body = request(
                api, "GET", path, query=query, accept=METADATA_LIST, timeout=REQUEST_TIMEOUT
            )
        except Exception as exc:
            _keep(_failed, key, (now, exc), FAILED_SECONDS)
            raise
        finally:
            with _guard:
                _reading.pop(key, None)
        found: Names = []
        for item in body.get("items") or []:
            meta = item.get("metadata") or {}
            if meta.get("name"):
                found.append((meta.get("namespace"), meta["name"], meta.get("creationTimestamp")))
        more = bool((body.get("metadata") or {}).get("continue"))
        _keep(_names, key, (now, found, more), CACHE_SECONDS)
        return found, more


def _keep[V: tuple[Any, ...]](cache: dict[Key, V], key: Key, value: V, seconds: float) -> None:
    """Store, and drop what is out of date once the cache is large. ``value[0]`` is its time."""
    if len(cache) >= _CACHE_ENTRIES:
        for old in [k for k, v in list(cache.items()) if value[0] - v[0] >= seconds]:
            cache.pop(old, None)
        if len(cache) >= _CACHE_ENTRIES:
            cache.clear()
    cache[key] = value


_ORDER = {kind.resource: at for at, kind in enumerate(KINDS)}


def _rank(text: str, hit: Hit) -> tuple[bool, bool, int, str, str, str, int]:
    """The exact name first, then names that start with the text, shorter ones first. The same
    name is kept together: by cluster, namespace, then kind."""
    lower = hit.name.lower()
    return (
        lower != text,
        not lower.startswith(text),
        len(hit.name),
        hit.name,
        hit.cluster_name,
        hit.namespace or "",
        _ORDER[hit.resource],
    )


def namespaces_for(user: Principal, cluster_id: str, namespace: str | None) -> list[str] | None:
    """Where the caller may look in a cluster. None: everywhere, cluster-wide kinds too.
    An empty list: nowhere."""
    allowed = user.access.namespaces(cluster_id)
    if namespace:
        return [namespace] if user.access.can("read", cluster_id, namespace) else []
    return None if allowed is None else sorted(allowed)


def search_cluster(
    cluster: FleetCluster,
    api: ApiClient,
    wanted: Wanted,
    namespaces: list[str] | None,
    deadline: Deadline,
) -> tuple[list[Hit], ClusterAnswer]:
    """One cluster's matches, best first. ``namespaces=None`` looks everywhere; a list limits the
    search to those namespaces and leaves cluster-wide kinds out."""
    jobs: list[tuple[Kind, str]] = []
    for kind in wanted.kinds:
        if namespaces is None:
            jobs.append((kind, resource_path(kind.group, kind.version, kind.resource)))
        elif kind.namespaced:
            jobs += [
                (kind, resource_path(kind.group, kind.version, kind.resource, ns))
                for ns in namespaces
            ]

    def run(job: tuple[Kind, str]) -> tuple[list[Hit], bool]:
        kind, path = job
        if deadline.passed:
            raise TimeoutError
        names, more = _names_at(cluster.id, api, path, wanted.selector)
        return [
            Hit(
                cluster_id=cluster.id,
                cluster_name=cluster.name,
                group=kind.group,
                version=kind.version,
                resource=kind.resource,
                kind=kind.kind,
                namespace=ns,
                name=name,
                created=created,
            )
            for ns, name, created in names
            if wanted.text in name.lower()
        ], more

    hits: list[Hit] = []
    problems: list[str] = []
    refused: list[str] = []
    if len(jobs) > MAX_REQUESTS:
        jobs = jobs[:MAX_REQUESTS]
        problems.append("Too many namespaces to search at once. Pick a namespace, or a kind")
    answered = 0
    pool = ThreadPoolExecutor(max_workers=8)
    try:
        futures = [pool.submit(run, job) for job in jobs]
        done, late = wait(futures, timeout=deadline.left)
        for future in done:
            try:
                found, more = future.result()
            except ApiException as exc:
                # A kind this cluster does not serve, or KubeiQ's role may not list: not a fault,
                # unless that is the answer for every kind.
                if exc.status in (403, 404):
                    refused.append(describe_error(exc))
                else:
                    problems.append(describe_error(exc))
                continue
            except TimeoutError:
                problems.append(SLOW)
                continue
            except Exception as exc:
                problems.append(describe_error(exc))
                continue
            answered += 1
            hits += found
            if more:
                problems.append(
                    f"Has more than {LIST_LIMIT} objects of a kind; the rest was not read"
                )
        if late:
            problems.append(SLOW)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    if refused and not answered and not problems:
        problems.append(refused[0])
    hits.sort(key=lambda h: _rank(wanted.text, h))
    state: Literal["ok", "partial", "failed"] = (
        "ok" if not problems else "partial" if answered else "failed"
    )
    answer = ClusterAnswer(
        cluster_id=cluster.id,
        name=cluster.name,
        state=state,
        error=problems[0] if problems else None,
        found=len(hits),
    )
    return hits[:PER_CLUSTER], answer


async def search(
    registry: ClusterRegistry,
    user: Principal,
    clusters: list[FleetCluster],
    wanted: Wanted,
) -> SearchResult:
    """Ask every cluster at once. A cluster where the caller may not look at all (the namespace
    asked for is not theirs) is left out; one that fails is listed with its reason."""
    scopes = {c.id: namespaces_for(user, c.id, wanted.namespace) for c in clusters}
    asked = [c for c in clusters if scopes[c.id] is None or scopes[c.id]]

    def work(
        cluster: FleetCluster, api: ApiClient, deadline: Deadline
    ) -> tuple[list[Hit], ClusterAnswer]:
        return search_cluster(cluster, api, wanted, scopes[cluster.id], deadline)

    def failed(cluster: FleetCluster, error: str) -> tuple[list[Hit], ClusterAnswer]:
        answer = ClusterAnswer(
            cluster_id=cluster.id, name=cluster.name, state="failed", error=error
        )
        return [], answer

    answers = await ask_each(registry, asked, CLUSTER_SECONDS, work, failed)
    hits = [hit for found, _ in answers for hit in found]
    hits.sort(key=lambda h: _rank(wanted.text, h))
    total = sum(answer.found for _, answer in answers)
    return SearchResult(
        hits=hits[:MAX_HITS],
        clusters=[answer for _, answer in answers],
        truncated=total > min(len(hits), MAX_HITS),
    )
