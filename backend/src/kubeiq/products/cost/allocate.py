"""Price a cluster as it was read (ADR 0060). Pure functions: a snapshot and prices in, money out.

A pod is charged for what it reserves: its requests, or what it uses when that is more, at the
rates of the node it runs on. That is how OpenCost allocates too, so the two can be compared.
What a node costs beyond what its pods are charged is idle, and shown as idle, never spread over
the workloads.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from kubeiq.products.cost.collect import Snapshot
from kubeiq.products.cost.opencost import Known
from kubeiq.products.cost.prices import (
    Basis,
    NodeRates,
    PriceSheet,
    PriceTable,
    node_rates,
    storage_gb_hour,
)
from kubeiq.usage.quantity import parse

GB = 2**30
WORKLOAD_KINDS = ("Deployment", "StatefulSet", "DaemonSet", "CronJob", "Job", "ReplicaSet")


def is_gpu(resource: str) -> bool:
    return resource.endswith("/gpu") or resource.startswith("nvidia.com/mig-")


def gpus_of(quantities: dict[str, Any] | None) -> float:
    return sum(parse(v) for k, v in (quantities or {}).items() if is_gpu(k))


@dataclass
class Container:
    name: str
    cpu_request: float | None
    memory_request: float | None  # bytes
    cpu_limit: float | None
    memory_limit: float | None
    cpu_usage: float | None = None  # now, from metrics-server
    memory_usage: float | None = None
    restarts: int = 0
    oom_killed: bool = False  # its last run ended that way
    oom_at: str | None = None  # when that run ended
    image: str = ""
    command: str = ""  # the program it starts, when the pod says


@dataclass
class Workload:
    namespace: str
    kind: str
    name: str

    @property
    def key(self) -> str:
        return f"{self.namespace}/{self.kind}/{self.name}"


@dataclass
class Pod:
    namespace: str
    name: str
    workload: Workload
    labels: dict[str, str]
    node: str | None
    phase: str
    containers: list[Container]
    gpus: float
    claims: list[str]  # the PersistentVolumeClaims it mounts
    created: str | None = None
    ready: bool = False
    cpu_request: float = 0.0
    memory_request: float = 0.0
    cpu_usage: float | None = None
    memory_usage: float | None = None
    # Per hour, at its node's rates. Zero while it is not on a node.
    cpu_cost: float = 0.0
    memory_cost: float = 0.0
    gpu_cost: float = 0.0
    basis: Basis = "generic"

    @property
    def cost(self) -> float:
        return self.cpu_cost + self.memory_cost + self.gpu_cost


@dataclass
class Node:
    name: str
    cores: float
    memory: float  # bytes
    gpus: float
    rates: NodeRates
    labels: dict[str, str]
    unschedulable: bool = False
    created: str | None = None
    allocated: float = 0.0  # per hour, charged to pods
    pods: int = 0
    cpu_requested: float = 0.0
    memory_requested: float = 0.0

    @property
    def idle(self) -> float:
        return max(0.0, self.rates.hourly - self.allocated)


@dataclass
class Claim:
    namespace: str
    name: str
    storage_class: str | None
    gb: float
    cost: float  # per hour
    labels: dict[str, str]
    phase: str
    volume: str | None
    mounted_by: list[Workload] = field(default_factory=list)
    created: str | None = None
    owned: bool = False  # another object owns it (an operator's database, a hibernated one)


@dataclass
class Volume:
    """A PersistentVolume no claim holds: it is paid for and nothing can use it."""

    name: str
    storage_class: str | None
    gb: float
    cost: float
    phase: str
    reclaim: str | None
    created: str | None = None


@dataclass
class Balancer:
    namespace: str
    name: str
    cost: float
    labels: dict[str, str]
    selector: dict[str, str]
    created: str | None = None
    owned: bool = False


@dataclass
class Priced:
    """A cluster with a price on everything. All money is per hour, in ``currency``."""

    currency: str
    nodes: list[Node]
    pods: list[Pod]
    claims: list[Claim]
    volumes: list[Volume]
    balancers: list[Balancer]
    metrics: bool
    snapshot: Snapshot
    storage_basis: Basis = "generic"  # what the price of the disks rests on

    @property
    def compute(self) -> float:
        return sum(n.rates.hourly for n in self.nodes)

    @property
    def storage(self) -> float:
        return sum(c.cost for c in self.claims) + sum(v.cost for v in self.volumes)

    @property
    def network(self) -> float:
        return sum(b.cost for b in self.balancers)

    @property
    def idle(self) -> float:
        return sum(n.idle for n in self.nodes)

    @property
    def total(self) -> float:
        return self.compute + self.storage + self.network


def _controller(meta: dict[str, Any]) -> dict[str, Any] | None:
    return next((o for o in meta.get("ownerReferences") or [] if o.get("controller")), None)


def owners(snapshot: Snapshot) -> dict[tuple[str, str, str], tuple[str, str]]:
    """(namespace, kind, name) of a ReplicaSet or Job -> the kind and name of what made it."""
    found: dict[tuple[str, str, str], tuple[str, str]] = {}
    for kind, items in (("ReplicaSet", "replicasets"), ("Job", "jobs")):
        for item in snapshot.of(items):
            meta = item.get("metadata") or {}
            owner = _controller(meta)
            if owner and owner.get("kind") in ("Deployment", "CronJob"):
                key = (str(meta.get("namespace")), kind, str(meta.get("name")))
                found[key] = (str(owner["kind"]), str(owner.get("name")))
    return found


def workload_of(
    meta: dict[str, Any], above: dict[tuple[str, str, str], tuple[str, str]]
) -> Workload:
    namespace = str(meta.get("namespace") or "")
    owner = _controller(meta)
    if owner is None:
        return Workload(namespace, "Pod", str(meta.get("name") or ""))
    kind, name = str(owner.get("kind") or "Pod"), str(owner.get("name") or "")
    kind, name = above.get((namespace, kind, name), (kind, name))
    return Workload(namespace, kind, name)


def _amount(section: dict[str, Any] | None, resource: str) -> float | None:
    value = (section or {}).get(resource)
    return parse(value) if value is not None else None


def _containers(pod: dict[str, Any]) -> list[Container]:
    spec = pod.get("spec") or {}
    statuses = {
        s.get("name"): s
        for s in ((pod.get("status") or {}).get("containerStatuses") or [])
        + ((pod.get("status") or {}).get("initContainerStatuses") or [])
    }
    # Sidecars are init containers that keep running; ordinary init containers end before the
    # app starts and are not what the pod reserves most of the time.
    running = list(spec.get("containers") or []) + [
        c for c in spec.get("initContainers") or [] if c.get("restartPolicy") == "Always"
    ]
    found = []
    for c in running:
        resources = c.get("resources") or {}
        requests, limits = resources.get("requests"), resources.get("limits")
        status = statuses.get(c.get("name")) or {}
        ended = (status.get("lastState") or {}).get("terminated") or {}
        started = [*(c.get("command") or []), *(c.get("args") or [])]
        found.append(
            Container(
                name=str(c.get("name") or ""),
                # A limit without a request is the request: Kubernetes fills it in that way.
                cpu_request=_first(_amount(requests, "cpu"), _amount(limits, "cpu")),
                memory_request=_first(_amount(requests, "memory"), _amount(limits, "memory")),
                cpu_limit=_amount(limits, "cpu"),
                memory_limit=_amount(limits, "memory"),
                restarts=int(status.get("restartCount") or 0),
                oom_killed=ended.get("reason") == "OOMKilled",
                oom_at=ended.get("finishedAt") if ended.get("reason") == "OOMKilled" else None,
                image=str(c.get("image") or ""),
                command=" ".join(str(part) for part in started[:3])[:200],
            )
        )
    return found


def _first(*values: float | None) -> float | None:
    return next((v for v in values if v is not None), None)


def _pod_gpus(pod: dict[str, Any]) -> float:
    return sum(
        max(
            gpus_of((c.get("resources") or {}).get("limits")),
            gpus_of((c.get("resources") or {}).get("requests")),
        )
        for c in (pod.get("spec") or {}).get("containers") or []
    )


def _usage(snapshot: Snapshot) -> dict[tuple[str, str], dict[str, tuple[float, float]]]:
    found: dict[tuple[str, str], dict[str, tuple[float, float]]] = {}
    for item in snapshot.usage or []:
        meta = item.get("metadata") or {}
        found[(str(meta.get("namespace")), str(meta.get("name")))] = {
            str(c.get("name")): (
                parse((c.get("usage") or {}).get("cpu")),
                parse((c.get("usage") or {}).get("memory")),
            )
            for c in item.get("containers") or []
        }
    return found


def price(
    snapshot: Snapshot, prices: PriceTable, rates: PriceSheet, known: Known | None = None
) -> Priced:
    """``known``: the prices an OpenCost in the cluster gave (ADR 0061), where it gave any."""
    known = known or Known()
    storage_basis: Basis = "custom" if rates.mode == "custom" else "generic"

    def disk(volume: str | None, storage_class: str | None) -> float:
        """A GB of this volume for an hour. The admin's price for its class wins."""
        nonlocal storage_basis
        theirs = known.volume_gb_hour.get(volume or "")
        if (
            theirs is None
            or rates.mode == "custom"
            or (storage_class or "") in rates.storage_classes
        ):
            return storage_gb_hour(storage_class, rates)
        storage_basis = "opencost"
        return theirs * rates.usd_rate

    nodes: dict[str, Node] = {}
    for item in snapshot.of("nodes"):
        meta, status = item.get("metadata") or {}, item.get("status") or {}
        capacity = status.get("capacity") or {}
        cores, memory = parse(capacity.get("cpu")), parse(capacity.get("memory"))
        gpus = gpus_of(capacity)
        nodes[str(meta.get("name"))] = Node(
            name=str(meta.get("name")),
            cores=cores,
            memory=memory,
            gpus=gpus,
            rates=node_rates(
                item,
                cores,
                memory / GB,
                gpus,
                prices,
                rates,
                known.nodes.get(str(meta.get("name"))),
            ),
            labels=meta.get("labels") or {},
            unschedulable=bool((item.get("spec") or {}).get("unschedulable")),
            created=meta.get("creationTimestamp"),
        )

    above = owners(snapshot)
    usage = _usage(snapshot)
    pods: list[Pod] = []
    for item in snapshot.of("pods"):
        meta, spec, status = item.get("metadata") or {}, item.get("spec") or {}, item.get("status")
        phase = str((status or {}).get("phase") or "")
        if phase in ("Succeeded", "Failed"):
            continue  # it holds nothing any more
        containers = _containers(item)
        measured = usage.get((str(meta.get("namespace")), str(meta.get("name"))))
        for c in containers:
            if measured and c.name in measured:
                c.cpu_usage, c.memory_usage = measured[c.name]
        pod = Pod(
            namespace=str(meta.get("namespace") or ""),
            name=str(meta.get("name") or ""),
            workload=workload_of(meta, above),
            labels=meta.get("labels") or {},
            node=spec.get("nodeName"),
            phase=phase,
            containers=containers,
            gpus=_pod_gpus(item),
            claims=[
                str(v["persistentVolumeClaim"].get("claimName"))
                for v in spec.get("volumes") or []
                if v.get("persistentVolumeClaim")
            ],
            created=meta.get("creationTimestamp"),
            ready=any(
                c.get("type") == "Ready" and c.get("status") == "True"
                for c in (status or {}).get("conditions") or []
            ),
        )
        overhead = spec.get("overhead") or {}
        pod.cpu_request = sum(c.cpu_request or 0 for c in containers) + parse(overhead.get("cpu"))
        pod.memory_request = sum(c.memory_request or 0 for c in containers) + parse(
            overhead.get("memory")
        )
        if measured is not None:
            pod.cpu_usage = sum(c.cpu_usage or 0 for c in containers)
            pod.memory_usage = sum(c.memory_usage or 0 for c in containers)
        node = nodes.get(pod.node or "")
        if node is not None:
            r = node.rates
            pod.cpu_cost = max(pod.cpu_request, pod.cpu_usage or 0) * r.cpu_core_hour
            pod.memory_cost = max(pod.memory_request, pod.memory_usage or 0) / GB * r.memory_gb_hour
            pod.gpu_cost = pod.gpus * r.gpu_hour
            pod.basis = r.basis
            node.pods += 1
            node.cpu_requested += pod.cpu_request
            node.memory_requested += pod.memory_request
        pods.append(pod)

    # Pods that use more than they asked for can add up to more than the node costs. Nobody pays
    # more than the node: bring them back to its price, in proportion.
    by_node: dict[str, list[Pod]] = defaultdict(list)
    for pod in pods:
        if pod.node in nodes:
            by_node[pod.node].append(pod)
    for name, on_node in by_node.items():
        node, charged = nodes[name], sum(p.cost for p in on_node)
        if charged > node.rates.hourly > 0:
            scale = node.rates.hourly / charged
            for p in on_node:
                p.cpu_cost, p.memory_cost, p.gpu_cost = (
                    p.cpu_cost * scale,
                    p.memory_cost * scale,
                    p.gpu_cost * scale,
                )
        node.allocated = sum(p.cost for p in on_node)

    mounted: dict[tuple[str, str], list[Workload]] = defaultdict(list)
    for pod in pods:
        for claim in pod.claims:
            if pod.workload.key not in {w.key for w in mounted[(pod.namespace, claim)]}:
                mounted[(pod.namespace, claim)].append(pod.workload)
    claims = []
    held: set[str] = set()
    for item in snapshot.of("persistentvolumeclaims"):
        meta, spec, status = item.get("metadata") or {}, item.get("spec") or {}, item.get("status")
        size = ((status or {}).get("capacity") or {}).get("storage") or (
            (spec.get("resources") or {}).get("requests") or {}
        ).get("storage")
        phase = str((status or {}).get("phase") or "")
        # A claim that is still waiting for a volume has no disk behind it yet.
        gb = parse(size) / GB if phase == "Bound" else 0.0
        storage_class = spec.get("storageClassName")
        if spec.get("volumeName"):
            held.add(str(spec["volumeName"]))
        claims.append(
            Claim(
                namespace=str(meta.get("namespace") or ""),
                name=str(meta.get("name") or ""),
                storage_class=storage_class,
                gb=gb,
                cost=gb * disk(spec.get("volumeName"), storage_class),
                labels=meta.get("labels") or {},
                phase=phase,
                volume=spec.get("volumeName"),
                mounted_by=mounted.get((str(meta.get("namespace")), str(meta.get("name"))), []),
                created=meta.get("creationTimestamp"),
                owned=bool(meta.get("ownerReferences")),
            )
        )
    volumes = []
    for item in snapshot.of("persistentvolumes"):
        meta, spec = item.get("metadata") or {}, item.get("spec") or {}
        if spec.get("claimRef") and str(meta.get("name")) in held:
            continue  # priced with its claim
        phase = str((item.get("status") or {}).get("phase") or "")
        if phase == "Bound":
            continue  # its claim is in a namespace that was not read
        gb = parse((spec.get("capacity") or {}).get("storage")) / GB
        volumes.append(
            Volume(
                name=str(meta.get("name") or ""),
                storage_class=spec.get("storageClassName"),
                gb=gb,
                cost=gb * disk(str(meta.get("name") or ""), spec.get("storageClassName")),
                phase=phase,
                reclaim=spec.get("persistentVolumeReclaimPolicy"),
                created=meta.get("creationTimestamp"),
            )
        )
    balancers = [
        Balancer(
            namespace=str((item.get("metadata") or {}).get("namespace") or ""),
            name=str((item.get("metadata") or {}).get("name") or ""),
            cost=rates.load_balancer_hour,
            labels=(item.get("metadata") or {}).get("labels") or {},
            selector=(item.get("spec") or {}).get("selector") or {},
            created=(item.get("metadata") or {}).get("creationTimestamp"),
            owned=bool((item.get("metadata") or {}).get("ownerReferences")),
        )
        for item in snapshot.of("services")
        if (item.get("spec") or {}).get("type") == "LoadBalancer"
    ]
    return Priced(
        currency=rates.currency,
        nodes=list(nodes.values()),
        pods=pods,
        claims=claims,
        volumes=volumes,
        balancers=balancers,
        metrics=snapshot.usage is not None,
        snapshot=snapshot,
        storage_basis=storage_basis,
    )
