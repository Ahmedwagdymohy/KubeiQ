"""One namespace at a glance: usage against requests and limits, quotas, and default limits.

Health is not judged here: the page reads the workload counts every screen shows
(``kubeiq/health``), and the warnings come from the event feed.
"""

from concurrent.futures import ThreadPoolExecutor
from typing import Any, Literal

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from pydantic import BaseModel, Field

from kubeiq.products.manager.enrich import pod_usage
from kubeiq.products.manager.kube import request, resource_path
from kubeiq.products.manager.resources import LIST_LIMIT
from kubeiq.usage.quantity import parse
from kubeiq.usage.summary import METRICS_MISSING

Unit = Literal["cores", "bytes", "count"]


class Measure(BaseModel):
    """CPU in cores or memory in bytes, over the namespace's unfinished pods."""

    used: float | None = None  # None without metrics-server: absent, never zero
    requested: float = 0
    limit: float = 0
    unlimited: int = 0  # containers that set no limit, so the total above is not a ceiling


class QuotaItem(BaseModel):
    resource: str  # "requests.cpu", "pods", "count/services"
    used: float
    hard: float
    unit: Unit


class Quota(BaseModel):
    name: str
    items: list[QuotaItem]


class LimitRule(BaseModel):
    """A LimitRange line, in the units it was written in."""

    name: str  # the LimitRange
    type: str  # "Container", "Pod", "PersistentVolumeClaim"
    resource: str
    default: str | None = None
    default_request: str | None = None
    min: str | None = None
    max: str | None = None


class NamespaceOverview(BaseModel):
    namespace: str
    created: str | None = None
    terminating: bool = False
    pods: int = 0
    containers: int = 0
    cpu: Measure = Field(default_factory=Measure)
    memory: Measure = Field(default_factory=Measure)
    metrics_error: str | None = None  # why usage is missing
    quotas: list[Quota] = Field(default_factory=list)
    limits: list[LimitRule] = Field(default_factory=list)
    unchecked: list[str] = Field(default_factory=list)  # what could not be read


def unit_of(resource: str) -> Unit:
    """From a quota's resource name: "requests.cpu", "limits.memory", "requests.storage", or a
    count of objects ("pods", "count/services", "gold.storageclass.storage.k8s.io/...")."""
    if resource.startswith("count/") or resource.endswith("persistentvolumeclaims"):
        return "count"
    last = resource.rsplit("/", 1)[-1].rsplit(".", 1)[-1]
    if last == "cpu":
        return "cores"
    return "bytes" if last in ("memory", "storage", "ephemeral-storage") else "count"


def quota(obj: dict[str, Any]) -> Quota:
    status = obj.get("status") or {}
    used = status.get("used") or {}
    hard = status.get("hard") or (obj.get("spec") or {}).get("hard") or {}
    return Quota(
        name=(obj.get("metadata") or {}).get("name", ""),
        items=[
            QuotaItem(resource=r, used=parse(used.get(r)), hard=parse(h), unit=unit_of(r))
            for r, h in sorted(hard.items())
        ],
    )


def limit_rules(obj: dict[str, Any]) -> list[LimitRule]:
    name = (obj.get("metadata") or {}).get("name", "")
    rules = []
    for line in (obj.get("spec") or {}).get("limits") or []:
        sides = {
            "default": line.get("default") or {},
            "default_request": line.get("defaultRequest") or {},
            "min": line.get("min") or {},
            "max": line.get("max") or {},
        }
        for resource in sorted({r for side in sides.values() for r in side}):
            values = {side: v[resource] for side, v in sides.items() if resource in v}
            rules.append(LimitRule(name=name, type=line["type"], resource=resource, **values))
    return rules


def _containers(pod: dict[str, Any]) -> list[dict[str, Any]]:
    return (pod.get("spec") or {}).get("containers") or []


def measure(pods: list[dict[str, Any]], resource: str, used: float | None) -> Measure:
    result = Measure(used=used)
    for pod in pods:
        for container in _containers(pod):
            resources = container.get("resources") or {}
            limit = (resources.get("limits") or {}).get(resource)
            # Kubernetes takes the limit as the request when only the limit is set.
            result.requested += parse((resources.get("requests") or {}).get(resource) or limit)
            result.limit += parse(limit)
            result.unlimited += limit is None
    return result


def overview(api: ApiClient, namespace: str) -> NamespaceOverview:
    """Pods must be readable; the rest is optional and named in ``unchecked`` when it is not."""
    unchecked: list[str] = []

    def optional(path: str, called: str) -> dict[str, Any]:
        try:
            found: dict[str, Any] = request(api, "GET", path)
            return found
        except Exception:
            unchecked.append(called)
            return {}

    with ThreadPoolExecutor(max_workers=5) as pool:
        pods_at = resource_path("", "v1", "pods", namespace)
        listed = pool.submit(request, api, "GET", pods_at, query=[("limit", LIST_LIMIT)])
        usage_of = pool.submit(pod_usage, api, namespace)
        about = pool.submit(_about, api, namespace)
        quotas = pool.submit(
            optional, resource_path("", "v1", "resourcequotas", namespace), "quotas"
        )
        ranges = pool.submit(
            optional, resource_path("", "v1", "limitranges", namespace), "default limits"
        )
    listing = listed.result()
    if (listing.get("metadata") or {}).get("continue"):
        unchecked.append(f"pods beyond the first {LIST_LIMIT}")
    pods = [
        p
        for p in listing.get("items") or []
        if (p.get("status") or {}).get("phase") not in ("Succeeded", "Failed")
    ]
    usage = usage_of.result()
    cpu = sum(cores for cores, _ in usage.values()) if usage else None
    memory = sum(size for _, size in usage.values()) if usage else None
    meta, status = about.result().get("metadata") or {}, about.result().get("status") or {}
    return NamespaceOverview(
        namespace=namespace,
        created=meta.get("creationTimestamp"),
        terminating=status.get("phase") == "Terminating",
        pods=len(pods),
        containers=sum(len(_containers(p)) for p in pods),
        cpu=measure(pods, "cpu", cpu),
        memory=measure(pods, "memory", memory),
        metrics_error=METRICS_MISSING if pods and not usage else None,
        quotas=[quota(q) for q in quotas.result().get("items") or []],
        limits=[rule for r in ranges.result().get("items") or [] for rule in limit_rules(r)],
        unchecked=unchecked,
    )


def _about(api: ApiClient, namespace: str) -> dict[str, Any]:
    """The Namespace itself. Credentials limited to a namespace may not read it, and that is
    fine; one that does not exist is an error."""
    try:
        found: dict[str, Any] = request(
            api, "GET", resource_path("", "v1", "namespaces", None, namespace)
        )
        return found
    except ApiException as exc:
        if exc.status == 404:
            raise
        return {}
