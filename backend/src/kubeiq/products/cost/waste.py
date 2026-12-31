"""Waste detectors (ADR 0062): things that cost money and do nothing, each with its evidence.

Like Cluster Doctor's detectors they are fixed rules over what was read, with no AI. A finding
says what it is, how sure the rule is, what would be saved a month and the command that ends it.
Nothing here changes a cluster.
"""

from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field

from kubeiq.products.cost import guard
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
MAKERS = ("deployments", "statefulsets", "daemonsets", "replicasets", "jobs", "cronjobs")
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
    # Read-only, and always offered first: what shows whether the finding is right.
    check: str | None = None
    command: str | None = None  # complete, to copy
    # The command stops or deletes something. The page shows it second, after the check.
    destructive: bool = False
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
    """Namespaces no finding is about: the cluster's own, and KubeiQ's and its agent's."""
    return namespace in SYSTEM or namespace.endswith("-system") or guard.is_ours(namespace)


def _ours(pods: list[Pod]) -> bool:
    """KubeiQ's own pods, in whatever namespace someone installed them."""
    return any(p.labels.get("app.kubernetes.io/name") in guard.APPS for p in pods)


def detect(
    priced: Priced,
    history: dict[Series, ContainerUsage],
    recommendations: list[Recommendation],
    sleeping: Callable[[str, str, str], bool] = lambda *_: False,
    now: datetime | None = None,
    sleeping_namespaces: frozenset[str] = frozenset(),
) -> list[Finding]:
    """Every finding, the most money first. ``sleeping``: a workload KubeiQ put to sleep on a
    schedule is not waste. ``sleeping_namespaces``: namespaces with a sleep schedule; what a
    sleeping workload needs when it wakes (its claims, its load balancer) is not waste either."""
    now = now or datetime.now(UTC)
    needed = _claim_users(priced)
    scaled = _autoscaled(priced)
    measuring_since = min((u.first for u in history.values()), default=None)
    found: list[Finding] = []
    workloads: dict[str, list[Pod]] = defaultdict(list)
    for pod in priced.pods:
        workloads[pod.workload.key].append(pod)
    gaps = priced.snapshot.gaps
    # Kinds that make pods and could not be read: what they mount or serve is unknown.
    unread = ", ".join(kind for kind in MAKERS if kind in gaps)

    idle: dict[str, Finding] = {}
    for key, pods in workloads.items():
        w = pods[0].workload
        if _system(w.namespace) or w.kind not in ("Deployment", "StatefulSet", "ReplicaSet", "Pod"):
            continue
        if _ours(pods):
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
                    check=_describe(w.kind, w.namespace, w.name),
                    command=_scale(w.kind, w.namespace, w.name),
                    destructive=True,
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
        # One quiet measurement proves nothing: every container needs a history that agrees.
        if quiet_now and quiet_before and hours >= 1 and age is not None and age > SETTLED:
            sure: Confidence = "medium" if hours >= IDLE_HOURS else "low"
            evidence = [
                f"Its busiest pod uses {round(now_cpu * 1000, 1)}m of CPU now",
                f"The highest hourly peak in {hours} measured hours stayed under "
                f"{int(IDLE_CPU * 1000)}m",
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
                check=_describe(w.kind, w.namespace, w.name),
                command=_scale(w.kind, w.namespace, w.name),
                destructive=True,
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
        if _ours(workloads.get(key, [])):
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
                # A Released volume still holds what its claim wrote.
                confidence="medium" if volume.phase == "Released" else "high",
                evidence=[
                    f"{round(volume.gb)} GB, storage class {volume.storage_class or 'none'}",
                    f"Created {_days(age)} ago. KubeiQ does not know when it was last used",
                    f"Reclaim policy {volume.reclaim or 'unknown'}"
                    + (
                        ": the disk stays after the volume is deleted"
                        if volume.reclaim == "Retain"
                        else ""
                    ),
                ],
                action="Check that the data is not needed, then delete the volume"
                + (" and its disk in the cloud console" if volume.reclaim == "Retain" else ""),
                check=f"kubectl describe persistentvolume {volume.name}",
                command=f"kubectl delete persistentvolume {volume.name}",
                destructive=True,
            )
        )

    if "pods" not in gaps:
        for claim in priced.claims:
            age = _age(claim.created, now)
            if claim.mounted_by or _system(claim.namespace) or age is None or age < SETTLED:
                continue
            if claim.phase != "Bound" or claim.namespace in sleeping_namespaces:
                continue  # no volume yet, so nothing is paid; or its namespace sleeps
            users = needed.get((claim.namespace, claim.name), [])
            if any(sleeping(claim.namespace, kind, name) for kind, name in users):
                continue  # it is what a sleeping workload wakes up to
            evidence = [
                f"{round(claim.gb)} GB, storage class {claim.storage_class or 'default'}",
                f"No pod mounts it now. It has existed for {_days(age)}; KubeiQ does not know "
                "when a pod last mounted it",
            ]
            said = " and ".join(f"{kind} {name}" for kind, name in users[:3])
            if users:
                evidence.append(f"{said} uses it and runs no pod with it now")
            if claim.owned:
                evidence.append("Another object owns it, such as an operator's database")
            if unread:
                evidence.append(f"KubeiQ could not read {unread}, so it cannot say who uses it")
            # A delete command only when KubeiQ read every kind that could mount it and found
            # nothing, and nothing owns it.
            offer = not users and not claim.owned and not unread
            found.append(
                Finding(
                    id=f"unused_claim:{claim.namespace}/PersistentVolumeClaim/{claim.name}",
                    type="unused_claim",
                    title=f"{claim.name} holds storage nobody mounts",
                    cause="No pod uses this volume claim now",
                    namespace=claim.namespace,
                    kind="PersistentVolumeClaim",
                    name=claim.name,
                    monthly=claim.cost * MONTH,
                    confidence="low",
                    evidence=evidence,
                    action=(
                        f"It belongs to {said}. Decide about that first: the claim is needed "
                        "the moment it runs again. Do not delete the claim on its own"
                    )
                    if users
                    else "Find out what owns or uses it first. Do not delete the claim on its own"
                    if not offer
                    else "Check who used it and that the data is not needed. Nothing in the "
                    "cluster refers to it now, but a person or a pipeline may still start a "
                    "pod with it",
                    check=f"kubectl -n {claim.namespace} describe pvc {claim.name}",
                    # Never a delete command while something would, or might, mount it again.
                    command=f"kubectl -n {claim.namespace} delete pvc {claim.name}"
                    if offer
                    else None,
                    destructive=offer,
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
            if _system(lb.namespace) or lb.namespace in sleeping_namespaces:
                continue
            behind = _selected(priced, lb.namespace, lb.selector)
            if any(sleeping(lb.namespace, kind, name) for kind, name in behind):
                continue  # asleep on a schedule: it answers again when it wakes
            said = " and ".join(f"{kind} {name}" for kind, name in behind[:3])
            # Pods its selector picks, ready or not: something is meant to answer here.
            picked = sum(
                1
                for pod in priced.snapshot.of("pods")
                if lb.selector
                and (pod.get("metadata") or {}).get("namespace") == lb.namespace
                and all(
                    ((pod.get("metadata") or {}).get("labels") or {}).get(k) == v
                    for k, v in lb.selector.items()
                )
            )
            blind = unread or ("pods" if "pods" in gaps else "")
            offer = not behind and not lb.owned and not picked and not blind
            more = []
            if picked and not behind:
                more.append(f"Its selector picks {picked} pods, and none of them is ready")
            if lb.owned:
                more.append("Another object owns it, such as an operator or a gateway")
            if blind:
                more.append(f"KubeiQ could not read {blind}, so it cannot say what is behind it")
            found.append(
                Finding(
                    id=f"idle_load_balancer:{lb.namespace}/Service/{lb.name}",
                    type="idle_load_balancer",
                    title=f"{lb.name} is a load balancer with nothing behind it",
                    cause="No ready pod answers this Service now",
                    namespace=lb.namespace,
                    kind="Service",
                    name=lb.name,
                    monthly=lb.cost * MONTH,
                    confidence="medium" if offer else "low",
                    evidence=[
                        f"It sends traffic to {said}, which has no ready pod now"
                        if behind
                        else "It has no ready endpoints"
                        if not offer
                        else "It has no ready endpoints, and no workload matches its selector",
                        "Selector: "
                        + (", ".join(f"{k}={v}" for k, v in lb.selector.items()) or "none"),
                        f"Created {_days(age)} ago",
                        *more,
                    ],
                    action=(
                        f"It belongs to {said}. Decide about that first: deleting the Service "
                        "gives up its address"
                    )
                    if behind
                    else "Find out what is meant to answer behind it first: deleting the "
                    "Service gives up its address"
                    if not offer
                    else "Check that nothing needs its address (DNS, a firewall rule), then "
                    "delete the Service or change its type to ClusterIP",
                    check=f"kubectl -n {lb.namespace} describe service {lb.name}",
                    command=f"kubectl -n {lb.namespace} delete service {lb.name}"
                    if offer
                    else None,
                    destructive=not behind,
                )
            )

    for kind, items in (("Deployment", "deployments"), ("StatefulSet", "statefulsets")):
        for item in priced.snapshot.of(items):
            meta, spec = item.get("metadata") or {}, item.get("spec") or {}
            namespace, name = str(meta.get("namespace")), str(meta.get("name"))
            if spec.get("replicas") != 0 or _system(namespace) or guard.is_ours(namespace, item):
                continue
            if sleeping(namespace, kind, name) or namespace in sleeping_namespaces:
                continue
            if (namespace, kind, name) in scaled:
                continue  # an autoscaler (HPA, or KEDA through its HPA) holds it at zero
            # The cluster does not record when a workload went to zero. KubeiQ knows it only
            # from its own measurements: when it last saw a pod of it, or that it never did.
            sightings = [u.last for key, u in history.items() if key[:3] == (namespace, kind, name)]
            since = max(sightings) if sightings else measuring_since
            if since is None or now - since < timedelta(days=7):
                continue
            how = (
                f"KubeiQ last measured a pod of it {_days(now - since)} ago"
                if sightings
                else f"KubeiQ has measured this cluster for {_days(now - since)} and never saw "
                "a pod of it"
            )
            found.append(
                Finding(
                    id=f"zero_replicas:{namespace}/{kind}/{name}",
                    type="zero_replicas",
                    title=f"{name} has been at zero for at least {_days(now - since)}",
                    cause="It runs no pods, so it costs nothing itself. Its volumes, load "
                    "balancers and configuration stay",
                    namespace=namespace,
                    kind=kind,
                    name=name,
                    monthly=0.0,
                    confidence="low",
                    evidence=["0 replicas wanted", how],
                    action="Ask its owner whether anyone will scale it up again. KubeiQ does "
                    "not know who scaled it down or why",
                    check=_describe(kind, namespace, name),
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


def _templates(priced: Priced) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    """(kind, the object, its pod template) of everything that makes pods."""
    found = []
    for kind, items in (
        ("Deployment", "deployments"),
        ("StatefulSet", "statefulsets"),
        ("DaemonSet", "daemonsets"),
        ("ReplicaSet", "replicasets"),
        ("Job", "jobs"),
    ):
        for item in priced.snapshot.of(items):
            found.append((kind, item, (item.get("spec") or {}).get("template") or {}))
    for item in priced.snapshot.of("cronjobs"):
        job = ((item.get("spec") or {}).get("jobTemplate") or {}).get("spec") or {}
        found.append(("CronJob", item, job.get("template") or {}))
    return found


def _claim_users(priced: Priced) -> dict[tuple[str, str], list[tuple[str, str]]]:
    """(namespace, claim) -> the (kind, name) of everything that would mount it: any workload
    whose pod template names the claim, a StatefulSet that made it from its templates, a CronJob.
    Whether such a workload runs a pod right now does not matter."""
    found: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
    for kind, item, template in _templates(priced):
        meta = item.get("metadata") or {}
        if kind in ("ReplicaSet", "Job") and meta.get("ownerReferences"):
            continue  # its Deployment or CronJob is listed
        for volume in (template.get("spec") or {}).get("volumes") or []:
            claim = (volume.get("persistentVolumeClaim") or {}).get("claimName")
            user = (kind, str(meta.get("name")))
            if claim and user not in found[(str(meta.get("namespace")), str(claim))]:
                found[(str(meta.get("namespace")), str(claim))].append(user)
    for (namespace, claim), owner in _claim_owners(priced).items():
        if ("StatefulSet", owner) not in found[(namespace, claim)]:
            found[(namespace, claim)].append(("StatefulSet", owner))
    return {key: users for key, users in found.items() if users}


def _selected(priced: Priced, namespace: str, selector: dict[str, str]) -> list[tuple[str, str]]:
    """The workloads whose pods a Service's selector would pick, running or not."""
    if not selector:
        return []
    found = []
    for kind, item, template in _templates(priced):
        meta = item.get("metadata") or {}
        if meta.get("namespace") != namespace or kind in ("ReplicaSet", "Job"):
            continue
        labels = (template.get("metadata") or {}).get("labels") or {}
        if all(labels.get(k) == v for k, v in selector.items()):
            found.append((kind, str(meta.get("name"))))
    return found


def _autoscaled(priced: Priced) -> set[tuple[str, str, str]]:
    """(namespace, kind, name) of what a HorizontalPodAutoscaler scales. KEDA makes one for
    every ScaledObject, also while it holds the workload at zero, so those are in here too."""
    found = set()
    for item in priced.snapshot.of("horizontalpodautoscalers"):
        ref = (item.get("spec") or {}).get("scaleTargetRef") or {}
        namespace = str((item.get("metadata") or {}).get("namespace"))
        found.add((namespace, str(ref.get("kind")), str(ref.get("name"))))
    return found


def _describe(kind: str, namespace: str, name: str) -> str | None:
    if kind not in ("Deployment", "StatefulSet", "ReplicaSet", "Pod"):
        return None
    return f"kubectl -n {namespace} describe {kind.lower()} {name}"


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
        "Savings are estimates at the same prices as the rest of Cluster Cost. Workloads of "
        "Kubernetes itself are left out here. Right-Sizing lists them",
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
