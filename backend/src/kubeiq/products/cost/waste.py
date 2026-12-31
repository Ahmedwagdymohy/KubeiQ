"""Waste detectors (ADR 0062): things that cost money and do nothing, each with its evidence.

Like Cluster Doctor's detectors they are fixed rules over what was read, with no AI. A finding
says what it is, how sure the rule is, what would be saved a month and the command that ends it.
Nothing here changes a cluster.
"""

from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field

from kubeiq.products.cost.allocate import Pod, Priced
from kubeiq.products.cost.models import RowBasis
from kubeiq.products.cost.prices import HOURS_PER_MONTH
from kubeiq.products.cost.rightsize import Confidence, Recommendation
from kubeiq.products.cost.usage import ContainerUsage, Series

MONTH = HOURS_PER_MONTH
SYSTEM = {
    "kube-system",
    "kube-public",
    "kube-node-lease",
    "local-path-storage",
    "gke-managed-system",
}
IDLE_CPU = 0.005  # cores a pod: below this for a day, nothing is using it
IDLE_HOURS = 24
SETTLED = timedelta(days=1)  # younger than this may still be starting, or be someone's test
MIN_MONTHLY = 1.0  # an over-requested workload that would save less is not worth a line
FAR_MORE = 2.0  # "far more than it uses": the request is at least this many times the need

WasteType = Literal[
    "idle_workload",
    "abandoned_namespace",
    "over_requested",
    "never_ready",
    "empty_node",
    "unattached_volume",
    "unused_claim",
    "idle_load_balancer",
    "zero_replicas",
]
TITLES: dict[str, str] = {
    "idle_workload": "Idle workloads",
    "abandoned_namespace": "Abandoned namespaces",
    "over_requested": "Workloads that request far more than they use",
    "never_ready": "Workloads that never became ready",
    "empty_node": "Nodes with nothing on them",
    "unattached_volume": "Volumes nothing claims",
    "unused_claim": "Volume claims no pod mounts",
    "idle_load_balancer": "Load balancers with nothing behind them",
    "zero_replicas": "Workloads scaled to zero",
}


class Finding(BaseModel):
    id: str  # "type:namespace/kind/name"
    type: WasteType
    title: str
    cause: str  # one sentence: why this is waste
    namespace: str | None
    kind: str
    name: str
    monthly: float  # what stops being paid, in the sheet's currency
    confidence: Confidence
    evidence: list[str]
    action: str  # what to do about it
    command: str | None = None  # complete, to copy
    basis: RowBasis = "generic"


class Savings(BaseModel):
    cluster_id: str
    currency: str
    monthly: float  # the cluster's run-rate
    idle_monthly: float | None
    possible_monthly: float  # every finding added up, none counted twice
    by_type: dict[str, float]
    findings: list[Finding]
    whole: bool
    measured_hours: int  # the longest history behind a finding
    notes: list[str] = Field(default_factory=list)


def _age(created: str | None, now: datetime) -> timedelta | None:
    if not created:
        return None
    try:
        return now - datetime.fromisoformat(created.replace("Z", "+00:00"))
    except ValueError:
        return None


def _days(age: timedelta | None) -> str:
    if age is None:
        return "an unknown time"
    if age < timedelta(days=2):
        return f"{max(1, int(age.total_seconds() // 3600))} hours"
    return f"{age.days} days"


def _system(namespace: str) -> bool:
    return namespace in SYSTEM or namespace.endswith("-system")


def detect(
    priced: Priced,
    history: dict[Series, ContainerUsage],
    recommendations: list[Recommendation],
    sleeping: Callable[[str, str, str], bool] = lambda *_: False,
    now: datetime | None = None,
) -> list[Finding]:
    """Every finding, the most money first. ``sleeping``: a workload KubeiQ put to sleep on a
    schedule is not waste."""
    now = now or datetime.now(UTC)
    found: list[Finding] = []
    workloads: dict[str, list[Pod]] = defaultdict(list)
    for pod in priced.pods:
        workloads[pod.workload.key].append(pod)
    gaps = priced.snapshot.gaps

    idle: dict[str, Finding] = {}
    for key, pods in workloads.items():
        w = pods[0].workload
        if _system(w.namespace) or w.kind not in ("Deployment", "StatefulSet", "ReplicaSet", "Pod"):
            continue
        running = [p for p in pods if p.node]
        age = min((a for p in pods if (a := _age(p.created, now)) is not None), default=None)
        cost = sum(p.cost for p in running) * MONTH
        basis = _basis(running)

        if running and not any(p.ready for p in pods) and age is not None and age > SETTLED:
            restarts = sum(c.restarts for p in pods for c in p.containers)
            found.append(
                Finding(
                    id=f"never_ready:{key}",
                    type="never_ready",
                    title=f"{w.name} holds resources and serves nothing",
                    cause=f"None of its {len(pods)} pods has been ready for {_days(age)}",
                    namespace=w.namespace,
                    kind=w.kind,
                    name=w.name,
                    monthly=cost,
                    confidence="high",
                    evidence=[
                        f"0 of {len(pods)} pods are ready",
                        f"The oldest pod started {_days(age)} ago",
                        f"{restarts} container restarts so far",
                    ],
                    action="Find out why it fails with Cluster Doctor, or scale it to zero until "
                    "someone fixes it",
                    command=_scale(w.kind, w.namespace, w.name),
                    basis=basis,
                )
            )
            continue

        measured = [
            history.get((w.namespace, w.kind, w.name, c.name))
            for p in running
            for c in p.containers
        ]
        if not running or priced.metrics is False:
            continue
        hours = min((m.hours if m else 0 for m in measured), default=0)
        peaks = [m.cpu_p95 if m else None for m in measured]
        now_cpu = max((p.cpu_usage or 0 for p in running), default=0.0)
        quiet_now = all(p.cpu_usage is not None and p.cpu_usage < IDLE_CPU for p in running)
        quiet_before = all(peak is not None and peak < IDLE_CPU for peak in peaks)
        if quiet_now and (quiet_before or hours == 0) and age is not None and age > SETTLED:
            sure: Confidence = "medium" if quiet_before and hours >= IDLE_HOURS else "low"
            evidence = [
                f"Its busiest pod uses {round(now_cpu * 1000, 1)}m of CPU now",
                (
                    f"The highest hourly peak in {hours} measured hours stayed under "
                    f"{int(IDLE_CPU * 1000)}m"
                    if quiet_before and hours
                    else "KubeiQ has no history of it yet: this is one measurement"
                ),
                "KubeiQ sees CPU and memory, not network traffic or disk",
            ]
            idle[key] = Finding(
                id=f"idle_workload:{key}",
                type="idle_workload",
                title=f"{w.name} does nothing",
                cause=f"Its {len(running)} {'pod uses' if len(running) == 1 else 'pods use'} "
                "almost no CPU",
                namespace=w.namespace,
                kind=w.kind,
                name=w.name,
                monthly=cost,
                confidence=sure,
                evidence=evidence,
                action="Ask its owner whether it is still needed, then scale it to zero or "
                "remove it",
                command=_scale(w.kind, w.namespace, w.name),
                basis=basis,
            )

    # A namespace where everything is idle is one finding, not one per workload.
    by_namespace: dict[str, list[str]] = defaultdict(list)
    for key, pods in workloads.items():
        if any(p.node for p in pods):
            by_namespace[pods[0].namespace].append(key)
    for namespace, keys in by_namespace.items():
        if len(keys) < 2 or not all(k in idle for k in keys):
            continue
        parts = [idle.pop(k) for k in keys]
        levels = {p.confidence for p in parts}
        found.append(
            Finding(
                id=f"abandoned_namespace:{namespace}",
                type="abandoned_namespace",
                title=f"Nothing in {namespace} does any work",
                cause=f"All {len(parts)} workloads in this namespace use almost no CPU",
                namespace=namespace,
                kind="Namespace",
                name=namespace,
                monthly=sum(p.monthly for p in parts),
                confidence="low" if "low" in levels else "medium",
                evidence=[
                    f"{p.name}: {p.evidence[0][0].lower()}{p.evidence[0][1:]}" for p in parts[:6]
                ]
                + ["KubeiQ sees CPU and memory, not network traffic or disk"],
                action="Ask its owner whether the namespace is still needed. A sleep schedule "
                "keeps it and stops paying for it outside working hours",
                basis="mixed" if len({p.basis for p in parts}) > 1 else parts[0].basis,
            )
        )
    found += idle.values()

    taken = {f.id.split(":", 1)[1] for f in found}  # idle or never ready: not also over-requested
    per_workload: dict[str, list[Recommendation]] = defaultdict(list)
    for rec in recommendations:
        per_workload[f"{rec.namespace}/{rec.kind}/{rec.name}"].append(rec)
    for key, recs in per_workload.items():
        saving = sum(r.monthly for r in recs)
        first = recs[0]
        if key in taken or first.namespace in {f.name for f in found if f.kind == "Namespace"}:
            continue
        if saving < MIN_MONTHLY or _system(first.namespace) or not any(_far(r) for r in recs):
            continue
        if any(r.direction != "lower" for r in recs):
            continue  # part of it needs more: that is right-sizing, not waste
        evidence = []
        for r in recs:
            if r.cpu.recommended is not None and r.cpu.request:
                seen = r.cpu.p95 if r.cpu.p95 is not None else r.cpu.now
                evidence.append(
                    f"{r.container} requests {_cpu(r.cpu.request)} of CPU and peaks at "
                    f"{_cpu(seen or 0)}"
                )
            if r.memory.recommended is not None and r.memory.request:
                seen = max(r.memory.peak or 0, r.memory.now or 0)
                evidence.append(
                    f"{r.container} requests {_memory(r.memory.request)} of memory and peaks at "
                    f"{_memory(seen)}"
                )
        evidence.append(
            f"Measured for {first.hours} hours" if first.hours else "From one measurement taken now"
        )
        found.append(
            Finding(
                id=f"over_requested:{key}",
                type="over_requested",
                title=f"{first.name} reserves much more than it uses",
                cause=f"Its {first.pods} {'pod reserves' if first.pods == 1 else 'pods reserve'} "
                "capacity that nothing else can use",
                namespace=first.namespace,
                kind=first.kind,
                name=first.name,
                monthly=saving,
                confidence=min((r.confidence for r in recs), key=["low", "medium", "high"].index),
                evidence=evidence,
                action="Lower its requests to what Right-Sizing recommends",
                basis=_basis([p for p in workloads.get(key, []) if p.node]),
            )
        )

    daemon_only = {n.name for n in priced.nodes}
    for pod in priced.pods:
        # A static pod (owned by its Node) marks a control plane node: never "empty".
        if pod.node and pod.workload.kind != "DaemonSet":
            daemon_only.discard(pod.node)
    for node in priced.nodes:
        age = _age(node.created, now)
        if (
            node.name not in daemon_only
            or len(priced.nodes) < 2
            or (age and age < timedelta(hours=1))
        ):
            continue
        found.append(
            Finding(
                id=f"empty_node:/Node/{node.name}",
                type="empty_node",
                title=f"{node.name} runs nothing of yours",
                cause="Only DaemonSet pods are on this node",
                namespace=None,
                kind="Node",
                name=node.name,
                monthly=node.rates.hourly * MONTH,
                confidence="medium" if not node.unschedulable else "high",
                evidence=[
                    f"{node.pods} pods, all from DaemonSets",
                    f"{node.rates.instance or 'Unknown machine'}, up for {_days(age)}",
                    "Cordoned: nothing new is scheduled on it"
                    if node.unschedulable
                    else "An autoscaler should remove it. If none does, see Autoscaling",
                ],
                action="Remove the node, or let the cluster autoscaler scale the group down",
                basis=node.rates.basis,
            )
        )

    for volume in priced.volumes:
        if volume.phase not in ("Available", "Released", "Failed"):
            continue
        age = _age(volume.created, now)
        found.append(
            Finding(
                id=f"unattached_volume:/PersistentVolume/{volume.name}",
                type="unattached_volume",
                title=f"{volume.name} is paid for and nothing can use it",
                cause=f"The volume is {volume.phase}: no claim holds it",
                namespace=None,
                kind="PersistentVolume",
                name=volume.name,
                monthly=volume.cost * MONTH,
                confidence="high",
                evidence=[
                    f"{round(volume.gb)} GB, storage class {volume.storage_class or 'none'}",
                    f"Created {_days(age)} ago",
                    f"Reclaim policy {volume.reclaim or 'unknown'}"
                    + (
                        ": the disk stays after the volume is deleted"
                        if volume.reclaim == "Retain"
                        else ""
                    ),
                ],
                action="Check that the data is not needed, then delete the volume"
                + (" and its disk in the cloud console" if volume.reclaim == "Retain" else ""),
                command=f"kubectl delete persistentvolume {volume.name}",
            )
        )

    if "pods" not in gaps:
        templates = _claim_owners(priced)
        for claim in priced.claims:
            age = _age(claim.created, now)
            if claim.mounted_by or _system(claim.namespace) or age is None or age < SETTLED:
                continue
            if claim.phase != "Bound":
                continue  # no volume yet, so nothing is paid
            owner = templates.get((claim.namespace, claim.name))
            evidence = [
                f"{round(claim.gb)} GB, storage class {claim.storage_class or 'default'}",
                f"Created {_days(age)} ago; no pod mounts it now",
            ]
            if owner:
                evidence.append(f"It belongs to StatefulSet {owner}, which has no pod for it")
            found.append(
                Finding(
                    id=f"unused_claim:{claim.namespace}/PersistentVolumeClaim/{claim.name}",
                    type="unused_claim",
                    title=f"{claim.name} holds storage nobody mounts",
                    cause="No pod uses this volume claim",
                    namespace=claim.namespace,
                    kind="PersistentVolumeClaim",
                    name=claim.name,
                    monthly=claim.cost * MONTH,
                    confidence="medium" if owner is None else "low",
                    evidence=evidence,
                    action="Check that the data is not needed (a Job or CronJob may mount it "
                    "now and then), then delete the claim",
                    command=f"kubectl -n {claim.namespace} delete pvc {claim.name}",
                )
            )

    if "endpointslices" not in gaps:
        ready: set[tuple[str, str]] = set()
        for item in priced.snapshot.of("endpointslices"):
            meta = item.get("metadata") or {}
            service = (meta.get("labels") or {}).get("kubernetes.io/service-name")
            if any(
                (e.get("conditions") or {}).get("ready") is not False and e.get("addresses")
                for e in item.get("endpoints") or []
            ):
                ready.add((str(meta.get("namespace")), str(service)))
        for lb in priced.balancers:
            age = _age(lb.created, now)
            if (lb.namespace, lb.name) in ready or (age is not None and age < SETTLED):
                continue
            found.append(
                Finding(
                    id=f"idle_load_balancer:{lb.namespace}/Service/{lb.name}",
                    type="idle_load_balancer",
                    title=f"{lb.name} is a load balancer with nothing behind it",
                    cause="No ready pod answers this Service",
                    namespace=lb.namespace,
                    kind="Service",
                    name=lb.name,
                    monthly=lb.cost * MONTH,
                    confidence="high",
                    evidence=[
                        "It has no ready endpoints",
                        "Selector: "
                        + (", ".join(f"{k}={v}" for k, v in lb.selector.items()) or "none"),
                        f"Created {_days(age)} ago",
                    ],
                    action="Delete the Service, or change its type to ClusterIP until it is needed",
                    command=f"kubectl -n {lb.namespace} delete service {lb.name}",
                )
            )

    for kind, items in (("Deployment", "deployments"), ("StatefulSet", "statefulsets")):
        for item in priced.snapshot.of(items):
            meta, spec = item.get("metadata") or {}, item.get("spec") or {}
            namespace, name = str(meta.get("namespace")), str(meta.get("name"))
            if spec.get("replicas") != 0 or _system(namespace) or sleeping(namespace, kind, name):
                continue
            changed = max(
                (
                    str(c.get("lastTransitionTime") or c.get("lastUpdateTime") or "")
                    for c in (item.get("status") or {}).get("conditions") or []
                ),
                default="",
            )
            age = _age(changed or meta.get("creationTimestamp"), now)
            if age is None or age < timedelta(days=7):
                continue
            found.append(
                Finding(
                    id=f"zero_replicas:{namespace}/{kind}/{name}",
                    type="zero_replicas",
                    title=f"{name} has been at zero for {_days(age)}",
                    cause="It runs no pods, so it costs nothing itself. Its volumes, load "
                    "balancers and configuration stay",
                    namespace=namespace,
                    kind=kind,
                    name=name,
                    monthly=0.0,
                    confidence="medium",
                    evidence=[f"0 replicas wanted, last changed {_days(age)} ago"],
                    action="Remove it if nobody will scale it up again",
                    command=f"kubectl -n {namespace} delete {kind.lower()} {name}",
                )
            )

    found.sort(key=lambda f: (-f.monthly, f.id))
    return found


def _far(rec: Recommendation) -> bool:
    return any(
        a.recommended is not None
        and a.request is not None
        and a.request >= FAR_MORE * a.recommended
        for a in (rec.cpu, rec.memory)
    )


def _claim_owners(priced: Priced) -> dict[tuple[str, str], str]:
    """Claims a StatefulSet made from its templates: (namespace, claim) -> its name."""
    found = {}
    names = {(c.namespace, c.name) for c in priced.claims}
    for item in priced.snapshot.of("statefulsets"):
        meta, spec = item.get("metadata") or {}, item.get("spec") or {}
        for template in spec.get("volumeClaimTemplates") or []:
            prefix = f"{(template.get('metadata') or {}).get('name')}-{meta.get('name')}-"
            for namespace, name in names:
                if namespace == meta.get("namespace") and name.startswith(prefix):
                    if name[len(prefix) :].isdigit():
                        found[(namespace, name)] = str(meta.get("name"))
    return found


def _basis(pods: list[Pod]) -> RowBasis:
    bases = {p.basis for p in pods}
    return "mixed" if len(bases) > 1 else next(iter(bases), "generic")


def _scale(kind: str, namespace: str, name: str) -> str | None:
    if kind not in ("Deployment", "StatefulSet"):
        return None
    return f"kubectl -n {namespace} scale {kind.lower()} {name} --replicas=0"


def _cpu(cores: float) -> str:
    return f"{round(cores * 1000)}m" if cores < 1 else f"{round(cores, 2):g} cores"


def _memory(amount: float) -> str:
    return f"{round(amount / 2**20)}Mi" if amount < 2**30 else f"{round(amount / 2**30, 1):g}Gi"


def summarize(
    cluster_id: str,
    priced: Priced,
    findings: list[Finding],
    namespaces: set[str] | None,
    hours: int,
) -> Savings:
    """What a reader may see. Someone with some namespaces sees their findings only."""
    whole = namespaces is None
    visible = [
        f
        for f in findings
        if whole or (f.namespace is not None and f.namespace in (namespaces or ()))
    ]
    by_type: dict[str, float] = {}
    for f in visible:
        by_type[f.type] = by_type.get(f.type, 0) + f.monthly
    notes = [
        "Savings are estimates at the same prices as the rest of Cluster Cost",
        "Lower requests and fewer pods free capacity. The bill falls when nodes are removed: "
        "by the cluster autoscaler, Karpenter, or by hand",
    ]
    if not priced.metrics:
        notes.append(
            "This cluster has no metrics-server, so idle and over-requested workloads cannot be "
            "found. Volumes, load balancers and workloads that never start still are"
        )
    spent = priced.total * MONTH
    return Savings(
        cluster_id=cluster_id,
        currency=priced.currency,
        monthly=spent if whole else 0.0,
        idle_monthly=priced.idle * MONTH if whole else None,
        possible_monthly=sum(f.monthly for f in visible),
        by_type=by_type,
        findings=visible,
        whole=whole,
        measured_hours=hours,
        notes=notes,
    )
