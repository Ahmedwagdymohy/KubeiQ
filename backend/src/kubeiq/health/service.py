"""Compute workload health for a cluster scope, from the evidence and the detectors."""

import asyncio
import time
from datetime import UTC, datetime

from kubernetes.client import ApiClient

from kubeiq.collectors.models import EvidenceBundle, Scope
from kubeiq.collectors.runner import collect_evidence
from kubeiq.detectors.correlate import correlate
from kubeiq.detectors.helpers import workload_of
from kubeiq.detectors.models import Incident, Severity
from kubeiq.detectors.registry import run_detectors
from kubeiq.health.models import UnhealthyWorkload, WorkloadHealth

WORKLOAD_KINDS = {"Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob", "Pod"}
CACHE_SECONDS = 20  # several screens ask at once; one look serves them all
_Key = tuple[str, str | None, bool]  # cluster, namespace, whether reasons may quote logs
_cache: dict[_Key, tuple[float, WorkloadHealth]] = {}
_locks: dict[_Key, asyncio.Lock] = {}


def workload_refs(bundle: EvidenceBundle) -> set[str]:
    """Every workload in the evidence: controllers, and what owns each pod (Jobs, bare Pods)."""
    refs = {w.ref for w in bundle.workloads}
    for pod in bundle.pods:
        ref = workload_of(pod)
        if ref.split("/", 1)[0] == "ReplicaSet":
            continue  # a ReplicaSet without its Deployment in view: counted through its pods
        refs.add(ref)
    return {r for r in refs if r.split("/", 1)[0] in WORKLOAD_KINDS}


def summarize(bundle: EvidenceBundle, incidents: list[Incident]) -> WorkloadHealth:
    """Health of one scope. Pure: the same bundle and incidents always give the same counts."""
    refs = workload_refs(bundle)
    unhealthy: dict[str, UnhealthyWorkload] = {}
    for incident in incidents:
        ref = incident.workload
        parts = ref.split("/")
        if parts[0] not in WORKLOAD_KINDS or len(parts) != 3:
            continue  # node and cluster-level incidents are not workloads
        refs.add(ref)
        root = incident.root
        unhealthy[ref] = UnhealthyWorkload(
            ref=ref,
            kind=parts[0],
            namespace=parts[1],
            name=parts[2],
            status="failing" if incident.severity == Severity.CRITICAL else "degraded",
            problem=root.type,
            reason=root.cause or root.summary,
            broken=root.resource if _other_object(root.resource, ref) else None,
        )
    items = sorted(unhealthy.values(), key=lambda w: (w.status != "failing", w.namespace, w.name))
    failing = sum(1 for w in items if w.status == "failing")
    return WorkloadHealth(
        cluster_id=bundle.scope.cluster_id,
        namespace=bundle.scope.namespace,
        total=len(refs),
        failing=failing,
        degraded=len(items) - failing,
        healthy=len(refs) - len(items),
        unhealthy=items,
        checked_at=bundle.collected_at,
        gaps=bundle.gaps,
    )


def _other_object(resource: str, workload: str) -> bool:
    """True when the broken object is not the workload or one of its pods."""
    kind = resource.split("/", 1)[0]
    return resource != workload and kind not in {"Pod", "ReplicaSet"}


def merge(cluster_id: str, parts: list[WorkloadHealth]) -> WorkloadHealth:
    """Several namespaces as one answer (a member who may read only some of them)."""
    unhealthy = sorted(
        (w for p in parts for w in p.unhealthy),
        key=lambda w: (w.status != "failing", w.namespace, w.name),
    )
    return WorkloadHealth(
        cluster_id=cluster_id,
        namespace=None,
        total=sum(p.total for p in parts),
        failing=sum(p.failing for p in parts),
        degraded=sum(p.degraded for p in parts),
        healthy=sum(p.healthy for p in parts),
        unhealthy=unhealthy,
        checked_at=min((p.checked_at for p in parts), default=datetime.now(UTC)),
        gaps=[g for p in parts for g in p.gaps],
    )


async def workload_health(
    api: ApiClient, scope: Scope, fresh: bool = False, with_logs: bool = True
) -> WorkloadHealth:
    key = (scope.cluster_id, scope.namespace, with_logs)
    async with _locks.setdefault(key, asyncio.Lock()):
        cached = _cache.get(key)
        if cached and not fresh and time.monotonic() - cached[0] < CACHE_SECONDS:
            return cached[1]
        bundle = await collect_evidence(api, scope, with_logs=with_logs)
        health = summarize(bundle, correlate(run_detectors(bundle)))
        _cache[key] = (time.monotonic(), health)
        return health


def forget(cluster_id: str | None = None) -> None:
    for key in [k for k in _cache if cluster_id is None or k[0] == cluster_id]:
        del _cache[key]
