"""What is around a failing workload: the part of the Cluster Map a model needs before it calls
any tool (ADR 0040).

Built from the evidence a scan already holds, with the platform's relations (ADR 0021), so it
costs no request and works when the Cluster Map product is off. Names only, with each object's
health: enough to see that the database two steps away is the one that is down.
"""

from collections import defaultdict, deque
from typing import Any

from kubeiq.collectors.models import EvidenceBundle
from kubeiq.detectors.models import Incident
from kubeiq.relations.edges import build_edges
from kubeiq.relations.models import Resource
from kubeiq.relations.resources import resources_from

MAX_OBJECTS = 24
MAX_HOPS = 2
_SIBLING_PODS = 3  # pods of one owner that are named; the rest are counted


def _extra(bundle: EvidenceBundle) -> list[Resource]:
    """Objects the bundle holds that ``resources_from`` leaves out: what sends traffic to a
    workload, what scales it and what it stores on."""
    found: list[Resource] = []
    for ingress in bundle.ingresses:
        found.append(
            Resource(
                kind="Ingress",
                name=ingress.name,
                namespace=ingress.namespace,
                refs={"Service": sorted({b.service for b in ingress.backends})},
            )
        )
    for scaler in bundle.autoscalers:
        kind, _, rest = scaler.target.partition("/")
        found.append(
            Resource(
                kind="HorizontalPodAutoscaler",
                name=scaler.name,
                namespace=scaler.namespace,
                refs={kind: [rest.rsplit("/", 1)[-1]]} if rest else {},
                facts={
                    "Replicas": f"{scaler.current} of {scaler.min_replicas}-{scaler.max_replicas}"
                },
            )
        )
    for claim in bundle.claims:
        bound = claim.phase == "Bound"
        found.append(
            Resource(
                kind="PersistentVolumeClaim",
                name=claim.name,
                namespace=claim.namespace,
                access_modes=claim.access_modes,
                status="healthy" if bound else "warning",
                reason=None if bound else f"Claim is {claim.phase}",
            )
        )
    return found


def _owners(bundle: EvidenceBundle, resources: list[Resource]) -> None:
    """A pod names its ReplicaSet, which a scan does not collect. Point it at the Deployment
    whose selector it matches, so the workload and its pods are one step apart."""
    by_namespace: dict[str, list[Any]] = defaultdict(list)
    for workload in bundle.workloads:
        by_namespace[workload.namespace].append(workload)
    for resource in resources:
        if resource.kind != "Pod" or not (resource.owner or "").startswith("ReplicaSet/"):
            continue
        for workload in by_namespace.get(resource.namespace or "", []):
            selector = workload.selector
            if selector and all(resource.labels.get(k) == v for k, v in selector.items()):
                resource.owner = f"{workload.kind}/{workload.name}"
                break


def neighbourhood(incident: Incident, bundle: EvidenceBundle) -> dict[str, Any] | None:
    """Objects within two relations of the incident, nearest first, and how they are linked.
    None when nothing is related."""
    resources = [*resources_from(bundle), *_extra(bundle)]
    _owners(bundle, resources)
    by_ref = {r.ref: r for r in resources}
    edges = build_edges(resources)
    linked: dict[str, set[str]] = defaultdict(set)
    for edge in edges:
        linked[edge.source].add(edge.target)
        linked[edge.target].add(edge.source)

    start = [ref for ref in dict.fromkeys([incident.workload, *incident.affected]) if ref in by_ref]
    if not start:
        return None
    distance = dict.fromkeys(start, 0)
    queue = deque(start)
    while queue:
        ref = queue.popleft()
        if distance[ref] >= MAX_HOPS:
            continue
        for other in sorted(linked[ref]):
            if other not in distance:
                distance[other] = distance[ref] + 1
                queue.append(other)

    # Healthy pods of one owner say nothing one by one.
    quiet: dict[str, int] = defaultdict(int)
    chosen: list[str] = []
    for ref in sorted(distance, key=lambda r: (distance[r], by_ref[r].status == "healthy", r)):
        if distance[ref] == 0:
            continue
        resource = by_ref[ref]
        if resource.kind == "Pod" and resource.status == "healthy":
            owner = resource.owner or ""
            quiet[owner] += 1
            if quiet[owner] > _SIBLING_PODS:
                continue
        chosen.append(ref)
    left_out = max(0, len(chosen) - MAX_OBJECTS)
    chosen = chosen[:MAX_OBJECTS]
    if not chosen:
        return None

    shown = set(chosen) | set(start)
    view: dict[str, Any] = {
        "objects": [_view(by_ref[ref], distance[ref]) for ref in chosen],
        "links": [
            f"{e.source} -> {e.target}" for e in edges if e.source in shown and e.target in shown
        ][: MAX_OBJECTS * 3],
    }
    if left_out:
        view["more_objects_not_listed"] = left_out
    return view


def _view(resource: Resource, steps: int) -> dict[str, Any]:
    view: dict[str, Any] = {"ref": resource.ref, "steps_away": steps, "health": resource.status}
    if resource.reason:
        view["reason"] = resource.reason[:160]
    if resource.facts and resource.status != "healthy":
        view["facts"] = dict(list(resource.facts.items())[:4])
    return view
