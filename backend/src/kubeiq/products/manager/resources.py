"""Lists, objects, events and logs for any resource kind. Secret values are never fetched."""

import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import yaml
from kubernetes.client import ApiClient

from kubeiq.clusters.kube import (
    METADATA_LIST,
    METADATA_ONLY,
    TABLE,
    hides_values,
    request,
    resource_path,
)
from kubeiq.products.manager import curated, enrich, forward
from kubeiq.products.manager.models import (
    Column,
    KubeEvent,
    ObjectDetail,
    PodLogs,
    ResourceList,
    Row,
    SearchHit,
    WorkloadPod,
)

LIST_LIMIT = 5000
EVENT_LIMIT = 50
MAX_LOG_LINES = 2000
MAX_LOG_BYTES = 1_000_000
_LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"


_HIDDEN_KINDS = {"secrets": "Secret", "configmaps": "ConfigMap"}


def is_secret(group: str, resource: str) -> bool:
    return group == "" and resource == "secrets"


def list_resources(
    api: ApiClient, group: str, version: str, resource: str, namespace: str | None
) -> ResourceList:
    path = resource_path(group, version, resource, namespace)
    enriched = (group, resource) in enrich.ENRICHED
    view = curated.VIEWS.get((group, resource))
    query: list[tuple[str, Any]] = [("limit", LIST_LIMIT)]
    if enriched or view:
        query.append(("includeObject", "Object"))  # the full object, for status details
    table = request(api, "GET", path, query=query, accept=TABLE)
    definitions = table.get("columnDefinitions") or []
    keep = [i for i, c in enumerate(definitions) if c.get("priority", 0) == 0]
    columns = [
        Column(
            name=definitions[i].get("name", ""),
            type=definitions[i].get("type", "string"),
            description=definitions[i].get("description", ""),
        )
        for i in keep
    ]
    table_rows = table.get("rows") or []
    truncated = bool((table.get("metadata") or {}).get("continue"))
    if view:
        return _curated_list(api, group, resource, namespace, view, table_rows, truncated)
    details = (
        enrich.extras(api, group, resource, namespace, [r.get("object") or {} for r in table_rows])
        if enriched
        else [None] * len(table_rows)
    )
    rows = []
    for row, extra in zip(table_rows, details, strict=True):
        meta = (row.get("object") or {}).get("metadata") or {}
        cells = row.get("cells") or []
        rows.append(
            Row(
                name=meta.get("name", cells[0] if cells else ""),
                namespace=meta.get("namespace"),
                created=meta.get("creationTimestamp"),
                cells=[cells[i] if i < len(cells) else None for i in keep],
                extra=extra,
            )
        )
    return ResourceList(columns=columns, rows=rows, truncated=truncated)


def _curated_list(
    api: ApiClient,
    group: str,
    resource: str,
    namespace: str | None,
    view: curated.View,
    table_rows: list[dict[str, Any]],
    truncated: bool,
) -> ResourceList:
    """A kind KubeiQ knows (ADR 0058): its own columns, read from the objects."""
    objects = [r.get("object") or {} for r in table_rows]
    readings = curated.read(api, group, resource, namespace, objects)
    names = ("Name", "Status", *view.columns, "Age")
    rows = []
    for obj, reading in zip(objects, readings, strict=True):
        meta = obj.get("metadata") or {}
        rows.append(
            Row(
                name=meta.get("name", ""),
                namespace=meta.get("namespace"),
                created=meta.get("creationTimestamp"),
                cells=[meta.get("name", ""), *curated.cells(view, reading), None],
                extra={"status": reading.status, "tone": reading.tone} if reading else None,
            )
        )
    return ResourceList(
        columns=[Column(name=name, type="string") for name in names],
        rows=rows,
        truncated=truncated,
    )


def clean(obj: dict[str, Any], secret: bool) -> dict[str, Any]:
    meta = obj.get("metadata") or {}
    meta.pop("managedFields", None)
    if secret:
        # Applied manifests can embed the Secret's data in this annotation.
        (meta.get("annotations") or {}).pop(_LAST_APPLIED, None)
        for key in ("data", "stringData", "binaryData"):
            obj.pop(key, None)
    return obj


def get_object(
    api: ApiClient, group: str, version: str, resource: str, namespace: str | None, name: str
) -> ObjectDetail:
    secret = hides_values(group, resource, name)
    path = resource_path(group, version, resource, namespace, name)
    obj = clean(
        request(api, "GET", path, accept=METADATA_ONLY if secret else "application/json"), secret
    )
    if secret:
        obj["kind"], obj["apiVersion"] = _HIDDEN_KINDS[resource], "v1"
    text = yaml.safe_dump(obj, sort_keys=False, allow_unicode=True, width=120)
    reading = (
        curated.read(api, group, resource, namespace, [obj])[0]
        if (group, resource) in curated.VIEWS
        else None
    )
    return ObjectDetail(
        object=obj,
        yaml=text,
        values_hidden=secret,
        port_forward=forward.port_forward(group, resource, namespace, name, obj),
        curated=reading,
    )


def events_for(api: ApiClient, kind: str, namespace: str | None, name: str) -> list[KubeEvent]:
    selector = f"involvedObject.name={name},involvedObject.kind={kind}"
    path = f"/api/v1/namespaces/{namespace}/events" if namespace else "/api/v1/events"
    resource_path("", "v1", "events", namespace)  # validates the namespace
    body = request(api, "GET", path, query=[("fieldSelector", selector), ("limit", 200)])
    events = []
    for item in body.get("items") or []:
        last = (
            item.get("lastTimestamp")
            or item.get("eventTime")
            or (item.get("metadata") or {}).get("creationTimestamp")
        )
        events.append(
            KubeEvent(
                type=item.get("type") or "Normal",
                reason=item.get("reason") or "",
                message=(item.get("message") or "").strip(),
                count=item.get("count") or 1,
                last_seen=last,
            )
        )
    events.sort(key=lambda e: e.last_seen or "", reverse=True)
    return events[:EVENT_LIMIT]


FEED_LIMIT = 200


def _feed_event(item: dict[str, Any]) -> KubeEvent:
    meta = item.get("metadata") or {}
    involved = item.get("involvedObject") or item.get("regarding") or {}
    source = item.get("source") or {}
    return KubeEvent(
        type=item.get("type") or "Normal",
        reason=item.get("reason") or "",
        message=(item.get("message") or item.get("note") or "").strip(),
        count=item.get("count") or (item.get("series") or {}).get("count") or 1,
        last_seen=item.get("lastTimestamp")
        or item.get("eventTime")
        or meta.get("creationTimestamp"),
        first_seen=item.get("firstTimestamp") or meta.get("creationTimestamp"),
        kind=involved.get("kind"),
        name=involved.get("name"),
        namespace=involved.get("namespace") or meta.get("namespace"),
        source=source.get("component") or item.get("reportingComponent") or None,
    )


def recent_events(
    api: ApiClient, namespaces: list[str] | None, warnings_only: bool, limit: int
) -> list[KubeEvent]:
    """The newest events of a cluster (or of some namespaces), newest first."""
    query: list[tuple[str, Any]] = [("limit", FEED_LIMIT)]
    if warnings_only:
        query.append(("fieldSelector", "type=Warning"))
    paths = (
        [resource_path("", "v1", "events")]
        if namespaces is None
        else [resource_path("", "v1", "events", ns) for ns in namespaces]
    )
    events = [
        _feed_event(item)
        for path in paths
        for item in (request(api, "GET", path, query=query).get("items") or [])
    ]
    events.sort(key=lambda e: e.last_seen or "", reverse=True)
    return events[:limit]


def pod_logs(
    api: ApiClient,
    namespace: str,
    pod: str,
    container: str | None,
    tail: int,
    previous: bool,
    since: str | None = None,
) -> PodLogs:
    """The last `tail` lines, or with `since` only the lines after that timestamp.

    `since` is the timestamp of the last line the caller already has, as Kubernetes wrote it.
    Kubernetes filters by the second, so the lines of that second come back again and the ones
    the caller has are dropped here.
    """
    obj = request(api, "GET", resource_path("", "v1", "pods", namespace, pod))
    spec = obj.get("spec") or {}
    containers = [c["name"] for c in spec.get("initContainers") or []] + [
        c["name"] for c in spec.get("containers") or []
    ]
    chosen = (
        container if container in containers else (spec.get("containers") or [{}])[0].get("name")
    )
    if not chosen:
        return PodLogs(container="", containers=containers, lines=[], truncated=False)
    tail = max(1, min(tail, MAX_LOG_LINES))
    query: list[tuple[str, Any]] = [
        ("container", chosen),
        ("tailLines", tail),
        ("limitBytes", MAX_LOG_BYTES),
        ("timestamps", "true"),
    ]
    if previous:
        query.append(("previous", "true"))
    if since:
        query.append(("sinceTime", _whole_second(since)))
    text = request(
        api,
        "GET",
        resource_path("", "v1", "pods", namespace, pod) + "/log",
        query=query,
        accept="*/*",
        raw=True,
    )
    lines = text.splitlines()
    truncated = len(lines) >= tail
    if since:
        lines = lines_after(lines, since)
    return PodLogs(container=chosen, containers=containers, lines=lines, truncated=truncated)


def _whole_second(stamp: str) -> str:
    """`2026-01-02T03:04:05.123456789Z` as `2026-01-02T03:04:05Z`, which is what sinceTime takes."""
    return re.sub(r"\.\d+", "", stamp, count=1)


def lines_after(lines: list[str], since: str) -> list[str]:
    """The lines written after the one stamped `since` (each line starts with its timestamp).

    When that line is no longer in the answer (more new lines than the tail), all of them are new.
    """
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].split(" ", 1)[0] == since:
            return lines[i + 1 :]
    return lines


# Kinds whose pods are found through spec.selector: their logs are the logs of those pods.
SELECTS_PODS = {
    ("apps", "deployments"),
    ("apps", "statefulsets"),
    ("apps", "daemonsets"),
    ("apps", "replicasets"),
    ("batch", "jobs"),
    ("", "services"),
}
MAX_WORKLOAD_PODS = 100


def label_selector(spec_selector: dict[str, Any] | None) -> str:
    """A Kubernetes label selector string from spec.selector (a LabelSelector, or a Service map)."""
    if not spec_selector:
        return ""
    if "matchLabels" not in spec_selector and "matchExpressions" not in spec_selector:
        return ",".join(f"{k}={v}" for k, v in spec_selector.items())  # Service selector
    parts = [f"{k}={v}" for k, v in (spec_selector.get("matchLabels") or {}).items()]
    for expr in spec_selector.get("matchExpressions") or []:
        key, op, values = expr.get("key"), expr.get("operator"), expr.get("values") or []
        if op == "In":
            parts.append(f"{key} in ({','.join(values)})")
        elif op == "NotIn":
            parts.append(f"{key} notin ({','.join(values)})")
        elif op == "Exists":
            parts.append(key)
        elif op == "DoesNotExist":
            parts.append(f"!{key}")
    return ",".join(parts)


def workload_pods(
    api: ApiClient, group: str, version: str, resource: str, namespace: str, name: str
) -> list[WorkloadPod]:
    """The pods a workload or Service selects, the ones with problems first."""
    if (group, resource) not in SELECTS_PODS:
        return []
    obj = request(api, "GET", resource_path(group, version, resource, namespace, name))
    selector = label_selector((obj.get("spec") or {}).get("selector"))
    if not selector:
        return []
    listing = request(
        api,
        "GET",
        resource_path("", "v1", "pods", namespace),
        query=[("labelSelector", selector), ("limit", MAX_WORKLOAD_PODS)],
    )
    pods = [_workload_pod(item) for item in listing.get("items") or []]
    return sorted(
        pods, key=lambda p: (p.ready.split("/")[0] == p.ready.split("/")[1], -p.restarts, p.name)
    )


def _workload_pod(item: dict[str, Any]) -> WorkloadPod:
    status = item.get("status") or {}
    statuses = (status.get("initContainerStatuses") or []) + (status.get("containerStatuses") or [])
    main = status.get("containerStatuses") or []
    waiting = next(
        (
            s["state"]["waiting"].get("reason")
            for s in statuses
            if (s.get("state") or {}).get("waiting")
        ),
        None,
    )
    total = len((item.get("spec") or {}).get("containers") or []) or len(main)
    return WorkloadPod(
        name=item["metadata"]["name"],
        status=waiting or status.get("phase") or "Unknown",
        ready=f"{sum(bool(s.get('ready')) for s in main)}/{total}",
        restarts=sum(int(s.get("restartCount") or 0) for s in statuses),
    )


# What the command palette finds by name: (group, version, resource, kind, namespaced).
SEARCH_KINDS = [
    ("apps", "v1", "deployments", "Deployment", True),
    ("apps", "v1", "statefulsets", "StatefulSet", True),
    ("apps", "v1", "daemonsets", "DaemonSet", True),
    ("batch", "v1", "cronjobs", "CronJob", True),
    ("batch", "v1", "jobs", "Job", True),
    ("", "v1", "pods", "Pod", True),
    ("", "v1", "services", "Service", True),
    ("networking.k8s.io", "v1", "ingresses", "Ingress", True),
    ("", "v1", "configmaps", "ConfigMap", True),
    ("", "v1", "secrets", "Secret", True),
    ("", "v1", "persistentvolumeclaims", "PersistentVolumeClaim", True),
    ("", "v1", "namespaces", "Namespace", False),
    ("", "v1", "nodes", "Node", False),
]
SEARCH_LIMIT = 40
_PER_KIND = 8
_SEARCH_TTL = 20.0
_names: dict[tuple[str, str], tuple[float, list[tuple[str | None, str]]]] = {}


def _names_at(cache_key: str, api: ApiClient, path: str) -> list[tuple[str | None, str]]:
    """(namespace, name) of every object at a list path; metadata only, cached briefly."""
    cached = _names.get((cache_key, path))
    if cached and time.monotonic() - cached[0] < _SEARCH_TTL:
        return cached[1]
    body = request(api, "GET", path, query=[("limit", LIST_LIMIT)], accept=METADATA_LIST)
    found = [
        ((item.get("metadata") or {}).get("namespace"), (item.get("metadata") or {})["name"])
        for item in body.get("items") or []
        if (item.get("metadata") or {}).get("name")
    ]
    _names[(cache_key, path)] = (time.monotonic(), found)
    return found


def search(
    cache_key: str, api: ApiClient, text: str, namespaces: list[str] | None
) -> list[SearchHit]:
    """Objects whose name contains ``text``, names that start with it first.

    ``namespaces=None`` searches everything (cluster-wide kinds too); a list limits the search to
    those namespaces, for members whose projects allow only some.
    """
    needle = text.strip().lower()
    if not needle:
        return []
    jobs: list[tuple[tuple[str, str, str, str, bool], str]] = []
    for kind in SEARCH_KINDS:
        group, version, resource, _, namespaced = kind
        if namespaces is None:
            jobs.append((kind, resource_path(group, version, resource)))
        elif namespaced:
            jobs += [(kind, resource_path(group, version, resource, ns)) for ns in namespaces]

    def run(job: tuple[tuple[str, str, str, str, bool], str]) -> list[SearchHit]:
        (group, version, resource, kind, _), path = job
        try:
            names = _names_at(cache_key, api, path)
        except Exception:
            return []  # a kind this identity may not list, or a missing API
        hits = [
            SearchHit(
                group=group, version=version, resource=resource, kind=kind, namespace=ns, name=n
            )
            for ns, n in names
            if needle in n.lower()
        ]
        hits.sort(key=lambda h: (not h.name.lower().startswith(needle), len(h.name), h.name))
        return hits[:_PER_KIND]

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = [hit for hits in pool.map(run, jobs) for hit in hits]
    results.sort(key=lambda h: (not h.name.lower().startswith(needle), len(h.name)))
    return results[:SEARCH_LIMIT]
