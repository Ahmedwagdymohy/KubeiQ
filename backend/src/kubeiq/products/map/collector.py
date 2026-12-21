"""Kinds the map shows beyond the troubleshooting collectors. Read-only; never lists Secrets."""

from collections.abc import Callable
from typing import Any

from kubernetes.client import ApiClient

from kubeiq.collectors import listing
from kubeiq.collectors.models import Gap, Scope
from kubeiq.products.map.models import Resource

# ConfigMaps every namespace gets; they only add noise to the map.
_SYSTEM_CONFIGMAPS = {"kube-root-ca.crt"}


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


def collect(api: ApiClient, scope: Scope) -> tuple[list[Resource], list[str], list[Gap]]:
    """Returns (resources, configmap names, gaps). A failing kind becomes a gap."""
    convert: dict[str, Callable[[Any], Resource | None]] = {
        "replicasets": replica_set,
        "jobs": job,
        "cronjobs": cron_job,
        "persistentvolumeclaims": pvc,
        "ingresses": ingress,
        "horizontalpodautoscalers": hpa,
    }
    found, gaps = listing.list_kinds(api, scope, [*convert, "configmaps"])
    resources = [
        resource
        for name, to_resource in convert.items()
        for item in found[name]
        if (resource := to_resource(item))
    ]
    configmaps = [
        f"{cm.metadata.namespace}/{cm.metadata.name}"
        for cm in found["configmaps"]
        if cm.metadata.name not in _SYSTEM_CONFIGMAPS
    ]
    return resources, configmaps, gaps
