"""What Cluster Cost reads from a cluster. Read-only, and never a Secret.

Everything is asked for as plain JSON lists, a page at a time. A kind that cannot be read becomes a
gap that the page shows; the rest is still priced.
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException

from kubeiq.core import k8s

PAGE = 500
MAX_ITEMS = 50_000  # per kind: a cluster larger than this is priced from what was read
_AT_ONCE = 6

# name -> path. Everything is read for the whole cluster: a node's price is shared by all its pods.
KINDS: dict[str, str] = {
    "nodes": "/api/v1/nodes",
    "pods": "/api/v1/pods",
    "namespaces": "/api/v1/namespaces",
    "persistentvolumeclaims": "/api/v1/persistentvolumeclaims",
    "persistentvolumes": "/api/v1/persistentvolumes",
    "services": "/api/v1/services",
    "endpointslices": "/apis/discovery.k8s.io/v1/endpointslices",
    "deployments": "/apis/apps/v1/deployments",
    "statefulsets": "/apis/apps/v1/statefulsets",
    "daemonsets": "/apis/apps/v1/daemonsets",
    "replicasets": "/apis/apps/v1/replicasets",
    "jobs": "/apis/batch/v1/jobs",
    "cronjobs": "/apis/batch/v1/cronjobs",
    "horizontalpodautoscalers": "/apis/autoscaling/v2/horizontalpodautoscalers",
    "poddisruptionbudgets": "/apis/policy/v1/poddisruptionbudgets",
}
POD_METRICS = "/apis/metrics.k8s.io/v1beta1/pods"
# Without these nothing can be priced; the others only take detail away.
NEEDED = ("nodes", "pods")


@dataclass
class Snapshot:
    """A cluster as it was read. ``usage`` is None when metrics-server did not answer."""

    items: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    usage: list[dict[str, Any]] | None = None
    gaps: dict[str, str] = field(default_factory=dict)  # kind -> why it could not be read

    def of(self, kind: str) -> list[dict[str, Any]]:
        return self.items.get(kind) or []


def _why(exc: Exception) -> str:
    if isinstance(exc, ApiException):
        if exc.status in (401, 403):
            return "KubeiQ may not read these. Apply the latest read-only role"
        if exc.status == 404:
            return "This cluster does not serve them"
        return f"The cluster answered {exc.status}"
    return (str(exc) or type(exc).__name__).splitlines()[0][:160]


def list_all(api: ApiClient, path: str, most: int = MAX_ITEMS) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    token = ""
    while True:
        query = [("limit", str(PAGE)), *([("continue", token)] if token else [])]
        page = k8s.get_json(api, path, query)
        found += page.get("items") or []
        token = (page.get("metadata") or {}).get("continue") or ""
        if not token or len(found) >= most:
            return found[:most]


def snapshot(api: ApiClient, kinds: tuple[str, ...] | None = None) -> Snapshot:
    """Read the cluster. Raises only when nodes or pods cannot be read."""
    names = list(kinds or KINDS)
    result = Snapshot()

    def one(name: str) -> tuple[str, list[dict[str, Any]] | Exception]:
        try:
            return name, list_all(api, KINDS[name])
        except Exception as exc:
            return name, exc

    def metrics() -> list[dict[str, Any]] | None:
        try:
            return list_all(api, POD_METRICS)
        except Exception:
            return None  # no metrics-server: prices rest on requests alone, and the page says so

    with ThreadPoolExecutor(_AT_ONCE) as pool:
        usage = pool.submit(metrics)
        for name, found in pool.map(one, names):
            if isinstance(found, Exception):
                if name in NEEDED:
                    raise found
                result.gaps[name] = _why(found)
            else:
                result.items[name] = found
        result.usage = usage.result()
    return result
