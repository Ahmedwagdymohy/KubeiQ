"""Reading what surrounds an object, in one round of small, short reads."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from kubernetes.client import ApiClient, CoreV1Api

from kubeiq.collectors import listing
from kubeiq.collectors.models import Gap, Scope
from kubeiq.collectors.pods import to_snapshot
from kubeiq.detectors.helpers import workload_of
from kubeiq.products.manager.actions import evictable
from kubeiq.products.manager.impact.models import Effect, ImpactObject, ImpactQuery, Tone
from kubeiq.products.manager.kube import request, resource_path
from kubeiq.relations import resources as convert
from kubeiq.relations.edges import build_edges, pointing_at
from kubeiq.relations.models import Edge, Resource

TIMEOUT = (2.0, 4.0)  # per read; someone is waiting in front of a dialog
MAX_PODS = 500
MAX_OBJECTS = 1000  # per kind
SHOWN = 6  # objects named per effect; the rest are counted


_CONVERT: dict[str, Callable[[Any], Resource | None]] = {
    "services": convert.service,
    "ingresses": convert.ingress,
    "poddisruptionbudgets": convert.disruption_budget,
    "horizontalpodautoscalers": convert.hpa,
    "persistentvolumeclaims": convert.pvc,
    **convert.GATEWAY_API,
}
_CALLED = {
    "pods": "pods",
    "services": "Services",
    "ingresses": "Ingresses",
    "poddisruptionbudgets": "disruption budgets",
    "horizontalpodautoscalers": "autoscalers",
    "persistentvolumeclaims": "volume claims",
    "gateways": "Gateways",
    "httproutes": "HTTP routes",
    "grpcroutes": "gRPC routes",
}

Readable = Callable[[str | None], bool]


@dataclass
class SeenPod:
    ref: str
    workload: str  # "Deployment/shop/web", or the pod itself when nothing owns it
    resource: Resource
    owned: bool
    evictable: bool
    pull_secrets: set[str]


def _pod(item: Any) -> SeenPod:
    snapshot = to_snapshot(item, datetime.now(UTC))
    owners = item.metadata.owner_references or []
    as_evicted = {
        "metadata": {
            "annotations": item.metadata.annotations or {},
            "ownerReferences": [{"kind": o.kind} for o in owners],
        },
        "status": {"phase": snapshot.phase},
    }
    return SeenPod(
        ref=snapshot.ref,
        workload=workload_of(snapshot),
        resource=convert.pod(snapshot),
        owned=bool(snapshot.owner),
        evictable=evictable(as_evicted),
        pull_secrets={s.name for s in item.spec.image_pull_secrets or [] if s.name},
    )


@dataclass
class Seen:
    """What was read for one question, and what was concluded from it."""

    api: ApiClient
    q: ImpactQuery
    readable: Readable
    effects: list[Effect] = field(default_factory=list)
    unchecked: list[str] = field(default_factory=list)
    pods: list[SeenPod] = field(default_factory=list)
    items: dict[str, list[Any]] = field(default_factory=dict)  # by resource name, as read
    resources: dict[str, Resource] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)

    def target(self) -> dict[str, Any]:
        q = self.q
        path = resource_path(q.group, q.version, q.resource, q.namespace, q.name)
        found: dict[str, Any] = request(self.api, "GET", path, timeout=TIMEOUT)
        return found

    def read(
        self,
        kinds: list[str],
        *,
        pods: dict[str, str] | None = None,
        routes: tuple[str, ...] = (),
        extra: list[Resource] | None = None,
    ) -> None:
        """Read these kinds in the object's namespace (everywhere for a node) and relate them.

        Routes are read everywhere: one in another namespace can send traffic to a Service here.
        ``pods`` are list options (a selector); None reads no pods. ``extra`` joins the relations.
        """
        scope = Scope(cluster_id="", namespace=self.q.namespace)
        with ThreadPoolExecutor(max_workers=3) as pool:
            listed = pool.submit(
                listing.list_kinds, self.api, scope, kinds, limit=MAX_OBJECTS, timeout=TIMEOUT
            )
            routed = pool.submit(self._routes, scope, routes) if routes else None
            podded = pool.submit(self._pods, pods) if pods is not None else None
            found, gaps = listed.result()
            if routed:
                more, route_gaps = routed.result()
                found, gaps = found | more, gaps + route_gaps
            if podded:
                self.pods, pod_gaps = podded.result()
                gaps += pod_gaps
        self.items |= found
        self.unchecked += [_said(g) for g in gaps]
        related = [p.resource for p in self.pods] + (extra or [])
        related += [
            r for name, items in found.items() for item in items if (r := _CONVERT[name](item))
        ]
        self.resources |= {r.ref: r for r in related}
        self.edges = build_edges(self.resources.values())

    def _routes(
        self, scope: Scope, names: tuple[str, ...]
    ) -> tuple[dict[str, list[dict[str, Any]]], list[Gap]]:
        everywhere = Scope(cluster_id="")
        found, gaps = listing.list_gateway_api(self.api, everywhere, names, MAX_OBJECTS, TIMEOUT)
        refused = tuple(g.collector for g in gaps if not found[g.collector])
        if refused and scope.namespace:
            # Credentials limited to a namespace still see the routes in it.
            found |= listing.list_gateway_api(self.api, scope, refused, MAX_OBJECTS, TIMEOUT)[0]
        return found, gaps

    def _pods(self, options: dict[str, str]) -> tuple[list[SeenPod], list[Gap]]:
        core = CoreV1Api(self.api)
        kw: dict[str, Any] = {**options, "limit": MAX_PODS, "_request_timeout": TIMEOUT}
        try:
            result: Any = (
                core.list_namespaced_pod(self.q.namespace, **kw)
                if self.q.namespace
                else core.list_pod_for_all_namespaces(**kw)
            )
        except Exception as exc:
            return [], [Gap(collector="pods", error=str(exc))]
        gaps = []
        if result.metadata and result.metadata._continue:
            gaps.append(Gap(collector="pods", error=f"Only the first {MAX_PODS} were read"))
        # Finished pods neither stop nor move, and get no traffic.
        running = [p for p in result.items if p.status.phase not in ("Succeeded", "Failed")]
        return [_pod(p) for p in running], gaps

    def pointing(self, refs: list[str], kinds: set[str]) -> list[Resource]:
        return [self.resources[r] for r in pointing_at(self.edges, refs, kinds)]

    def say(
        self,
        tone: Tone,
        text: str,
        about: list[Resource] | None = None,
        detail: Callable[[Resource], str | None] = lambda r: None,
    ) -> None:
        about = about or []
        visible = [r for r in about if self.readable(r.namespace)]
        self.effects.append(
            Effect(
                tone=tone,
                text=text,
                objects=[
                    ImpactObject(kind=r.kind, name=r.name, namespace=r.namespace, detail=detail(r))
                    for r in visible[:SHOWN]
                ],
                more=max(0, len(visible) - SHOWN),
                hidden=len(about) - len(visible),
            )
        )


def _said(gap: Gap) -> str:
    called = _CALLED.get(gap.collector, gap.collector)
    if gap.error.startswith("Only the first"):
        limit = gap.error.split()[3]
        return f"{called} beyond the first {limit}"
    return called
