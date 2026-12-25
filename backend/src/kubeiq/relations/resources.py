"""Kubernetes objects as ``Resource``: from the evidence collectors and from the API client."""

import re
from collections.abc import Callable
from typing import Any

from kubeiq.collectors.models import EnvSource, EvidenceBundle, PodSnapshot
from kubeiq.relations.models import PodSelector, Resource

_VOLUME = re.compile(r"^[^:]+: (configMap|secret|pvc)/(.+)$")
_REF_KINDS = {"configMap": "ConfigMap", "secret": "Secret", "pvc": "PersistentVolumeClaim"}


def _pod_refs(pod: PodSnapshot) -> dict[str, list[str]]:
    refs: dict[str, set[str]] = {}

    def add(kind: str, name: str) -> None:
        refs.setdefault(_REF_KINDS[kind], set()).add(name)

    for volume in pod.volumes:
        found = _VOLUME.match(volume)
        if found:
            add(found.group(1), found.group(2))
    for c in pod.containers:
        for source in c.env_from:
            kind, _, name = source.partition("/")
            if kind in _REF_KINDS:
                add(kind, name)
        for env in c.env:
            if env.ref and env.source in (EnvSource.SECRET, EnvSource.CONFIG_MAP):
                add(env.source.value, env.ref.split("/")[0])
    return {kind: sorted(names) for kind, names in refs.items()}


def pod(pod: PodSnapshot) -> Resource:
    app = [c for c in pod.containers if not c.init]
    ready = sum(c.ready for c in app)
    restarts = sum(c.restart_count for c in pod.containers)
    facts = {"Phase": pod.phase, "Ready": f"{ready}/{len(app)}", "Restarts": str(restarts)}
    if pod.node:
        facts["Node"] = pod.node
    reason = next((c.reason for c in pod.containers if c.reason), None) or pod.reason
    return Resource(
        kind="Pod",
        name=pod.name,
        namespace=pod.namespace,
        owner=pod.owner,
        labels=pod.labels,
        refs=_pod_refs(pod),
        facts=facts,
        status="warning" if pod.unhealthy else "healthy",
        reason=reason if pod.unhealthy else None,
    )


def resources_from(bundle: EvidenceBundle) -> list[Resource]:
    resources = [pod(p) for p in bundle.pods]
    for w in bundle.workloads:
        short = w.ready < w.desired
        resources.append(
            Resource(
                kind=w.kind,
                name=w.name,
                namespace=w.namespace,
                labels=w.labels,
                selector=w.selector,
                claim_templates=w.claim_templates,
                facts={"Ready": f"{w.ready}/{w.desired}", "Up to date": str(w.updated)}
                | ({"Volume claims": ", ".join(w.claim_templates)} if w.claim_templates else {}),
                status="warning" if short else "healthy",
                reason=f"{w.ready} of {w.desired} replicas ready" if short else None,
            )
        )
    for s in bundle.services:
        empty = bool(s.selector) and s.ready_endpoints == 0
        facts = {"Type": s.type, "Endpoints": f"{s.ready_endpoints} ready"}
        if s.ports:
            facts["Ports"] = ", ".join(s.ports)
        resources.append(
            Resource(
                kind="Service",
                name=s.name,
                namespace=s.namespace,
                labels=s.labels,
                selector=s.selector,
                facts=facts,
                status="warning" if empty else "healthy",
                reason="No ready endpoints" if empty else None,
            )
        )
    return resources


def _owner(meta: Any) -> str | None:
    owner = next((o for o in meta.owner_references or [] if o.controller), None)
    return f"{owner.kind}/{owner.name}" if owner else None


def replica_set(rs: Any) -> Resource | None:
    desired = rs.spec.replicas or 0
    if desired == 0:
        return None  # old revisions kept for rollback
    ready = rs.status.ready_replicas or 0
    return Resource(
        kind="ReplicaSet",
        name=rs.metadata.name,
        namespace=rs.metadata.namespace,
        owner=_owner(rs.metadata),
        labels=rs.metadata.labels or {},
        facts={"Ready": f"{ready}/{desired}"},
        status="healthy" if ready >= desired else "warning",
        reason=None if ready >= desired else f"{ready} of {desired} replicas ready",
    )


def job(j: Any) -> Resource:
    status = j.status
    failed, succeeded = status.failed or 0, status.succeeded or 0
    done = any(c.type == "Complete" and c.status == "True" for c in status.conditions or [])
    broken = any(c.type == "Failed" and c.status == "True" for c in status.conditions or [])
    return Resource(
        kind="Job",
        name=j.metadata.name,
        namespace=j.metadata.namespace,
        owner=_owner(j.metadata),
        labels=j.metadata.labels or {},
        facts={
            "Succeeded": str(succeeded),
            "Failed": str(failed),
            "Active": str(status.active or 0),
        },
        status="error" if broken else "healthy" if done or not failed else "warning",
        reason="Job failed" if broken else None,
    )


def cron_job(cj: Any) -> Resource:
    last = cj.status.last_schedule_time if cj.status else None
    facts = {"Schedule": cj.spec.schedule}
    if cj.spec.suspend:
        facts["Suspended"] = "yes"
    if last:
        facts["Last run"] = last.isoformat(timespec="minutes")
    return Resource(
        kind="CronJob",
        name=cj.metadata.name,
        namespace=cj.metadata.namespace,
        labels=cj.metadata.labels or {},
        facts=facts,
    )


def pvc(claim: Any) -> Resource:
    phase = claim.status.phase or "Unknown"
    capacity = (claim.status.capacity or {}).get("storage") or (
        (claim.spec.resources.requests or {}).get("storage") if claim.spec.resources else None
    )
    facts = {"Phase": phase}
    if capacity:
        facts["Size"] = capacity
    if claim.spec.storage_class_name:
        facts["Storage class"] = claim.spec.storage_class_name
    return Resource(
        kind="PersistentVolumeClaim",
        name=claim.metadata.name,
        namespace=claim.metadata.namespace,
        labels=claim.metadata.labels or {},
        access_modes=list(claim.spec.access_modes or []),
        facts=facts,
        status="error" if phase == "Lost" else "warning" if phase == "Pending" else "healthy",
        reason={"Lost": "Volume lost", "Pending": "Not bound to a volume"}.get(phase),
    )


def ingress(ing: Any) -> Resource:
    services: list[str] = []
    hosts: list[str] = []
    backend = ing.spec.default_backend
    if backend and backend.service:
        services.append(backend.service.name)
    for rule in ing.spec.rules or []:
        if rule.host:
            hosts.append(rule.host)
        for path in rule.http.paths if rule.http else []:
            if path.backend.service:
                services.append(path.backend.service.name)
    tls = [t.secret_name for t in ing.spec.tls or [] if t.secret_name]
    facts = {"Hosts": ", ".join(hosts)} if hosts else {}
    return Resource(
        kind="Ingress",
        name=ing.metadata.name,
        namespace=ing.metadata.namespace,
        labels=ing.metadata.labels or {},
        refs={"Service": sorted(set(services)), "Secret": sorted(set(tls))},
        facts=facts,
    )


def hpa(h: Any) -> Resource:
    target = h.spec.scale_target_ref
    return Resource(
        kind="HorizontalPodAutoscaler",
        name=h.metadata.name,
        namespace=h.metadata.namespace,
        labels=h.metadata.labels or {},
        refs={target.kind: [target.name]},
        facts={
            "Replicas": f"{h.status.current_replicas or 0} (min {h.spec.min_replicas or 1}, "
            f"max {h.spec.max_replicas})"
        },
    )


def service(s: Any) -> Resource:
    return Resource(
        kind="Service",
        name=s.metadata.name,
        namespace=s.metadata.namespace,
        labels=s.metadata.labels or {},
        selector=s.spec.selector or {},
        facts={"Type": s.spec.type or "ClusterIP"},
    )


def disruption_budget(b: Any) -> Resource:
    """How many pods a drain may take right now, as the budget's controller last worked out."""
    spec, status = b.spec, b.status
    asks = (
        f"at most {spec.max_unavailable} unavailable"
        if spec.max_unavailable is not None
        else f"at least {spec.min_available if spec.min_available is not None else 1} available"
    )
    facts = {"Asks for": asks}
    if status:
        facts["Disruptions allowed"] = str(status.disruptions_allowed or 0)
    return Resource(
        kind="PodDisruptionBudget",
        name=b.metadata.name,
        namespace=b.metadata.namespace,
        labels=b.metadata.labels or {},
        pod_selector=PodSelector.of(spec.selector),
        facts=facts,
    )


def network_policy(np: Any) -> Resource:
    types = [t.lower() for t in np.spec.policy_types or ["Ingress"]]
    # A direction it controls without a single rule is closed.
    closed = [t for t in types if not getattr(np.spec, t, None)]
    selector = PodSelector.of(np.spec.pod_selector) or PodSelector()
    facts = {
        "Controls": " and ".join(types),
        "Applies to": "every pod in the namespace" if selector.everything else "selected pods",
    }
    if closed:
        facts["Allows no"] = " or ".join(closed)
    return Resource(
        kind="NetworkPolicy",
        name=np.metadata.name,
        namespace=np.metadata.namespace,
        labels=np.metadata.labels or {},
        pod_selector=selector,
        facts=facts,
    )


def _named(kind: str, item: dict[str, Any], **fields: Any) -> Resource:
    meta = item.get("metadata") or {}
    return Resource(
        kind=kind,
        name=meta.get("name", ""),
        namespace=meta.get("namespace"),
        labels=meta.get("labels") or {},
        **fields,
    )


def _refusal(conditions: list[dict[str, Any]], good: set[str]) -> str | None:
    """Why a Gateway API object does not work, from the conditions that should be true."""
    for c in conditions:
        if c.get("type") in good and c.get("status") == "False":
            return f"{c['type']} is false: {c.get('reason') or 'no reason given'}"
    return None


def _target(ref: dict[str, Any], kind: str, group: str) -> str | None:
    """The name in a parentRef or backendRef of this kind, with its namespace when it has one."""
    if ref.get("kind", kind) != kind or ref.get("group", group) != group or not ref.get("name"):
        return None
    return f"{ref['namespace']}/{ref['name']}" if ref.get("namespace") else ref["name"]


_GATEWAY_GROUP = "gateway.networking.k8s.io"


def gateway(item: dict[str, Any]) -> Resource:
    spec, status = item.get("spec") or {}, item.get("status") or {}
    listeners = spec.get("listeners") or []
    certificates = [
        name
        for listener in listeners
        for ref in (listener.get("tls") or {}).get("certificateRefs") or []
        if (name := _target(ref, "Secret", ""))
    ]
    facts = {"Class": spec.get("gatewayClassName", "")}
    if listeners:
        facts["Listens on"] = ", ".join(
            f"{x.get('protocol', '')} {x.get('port', '')}".strip() for x in listeners
        )
    addresses = [a["value"] for a in status.get("addresses") or [] if a.get("value")]
    if addresses:
        facts["Address"] = ", ".join(addresses)
    problem = _refusal(status.get("conditions") or [], {"Accepted", "Programmed"})
    return _named(
        "Gateway",
        item,
        refs={"Secret": sorted({c for c in certificates if "/" not in c})},
        facts=facts,
        status="warning" if problem else "healthy",
        reason=problem,
    )


def _route(kind: str) -> Callable[[dict[str, Any]], Resource]:
    def convert(item: dict[str, Any]) -> Resource:
        spec = item.get("spec") or {}
        gateways = {_target(r, "Gateway", _GATEWAY_GROUP) for r in spec.get("parentRefs") or []}
        services = {
            _target(backend, "Service", "")
            for rule in spec.get("rules") or []
            for backend in rule.get("backendRefs") or []
        }
        facts = {}
        if hosts := spec.get("hostnames"):
            facts["Hosts"] = ", ".join(hosts)
        if named := sorted(g for g in gateways if g):
            facts["Gateway"] = ", ".join(named)
        parents = (item.get("status") or {}).get("parents") or []
        conditions = [c for p in parents for c in p.get("conditions") or []]
        problem = _refusal(conditions, {"Accepted", "ResolvedRefs"})
        return _named(
            kind,
            item,
            refs={"Gateway": named, "Service": sorted(s for s in services if s)},
            facts=facts,
            status="warning" if problem else "healthy",
            reason=problem,
        )

    return convert


http_route = _route("HTTPRoute")
grpc_route = _route("GRPCRoute")

# Resource names of the Gateway API kinds, as ``listing.list_gateway_api`` returns them.
GATEWAY_API: dict[str, Callable[[Any], Resource | None]] = {
    "gateways": gateway,
    "httproutes": http_route,
    "grpcroutes": grpc_route,
}
