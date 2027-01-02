"""The autoscaler advisor (ADR 0066): why nodes that are mostly empty stay.

Karpenter and the Cluster Autoscaler remove a node only when every pod on it may be moved. One
strict PodDisruptionBudget or one annotation stops that without an error anywhere. This reads
what is already in the cluster and names the object that holds the nodes. It advises; it never
changes an autoscaler's settings and never drains a node.
"""

from typing import Any, Literal

from kubernetes.client import ApiClient
from pydantic import BaseModel

from kubeiq.core import k8s
from kubeiq.products.cost.allocate import Pod, Priced
from kubeiq.products.cost.prices import HOURS_PER_MONTH

NODEPOOLS = ("/apis/karpenter.sh/v1/nodepools", "/apis/karpenter.sh/v1beta1/nodepools")
VPAS = "/apis/autoscaling.k8s.io/v1/verticalpodautoscalers"
MAX_OBJECTS = 10
FEW_TYPES = 3
IDLE_SHARE = 0.3
_SYSTEM = ("kube-system", "kube-node-lease", "kube-public")
_KARPENTER_PIN = "karpenter.sh/do-not-disrupt"
_CA_PIN = "cluster-autoscaler.kubernetes.io/safe-to-evict"
_CA_NODE_PIN = "cluster-autoscaler.kubernetes.io/scale-down-disabled"

Autoscaler = Literal["karpenter", "cluster_autoscaler", "none"]
Tone = Literal["blocks", "limits", "info"]
Kind = Literal[
    "pdb_never",
    "pdb_unhealthy",
    "pinned_pods",
    "pinned_nodes",
    "bare_pods",
    "local_storage",
    "pool_never",
    "pool_window",
    "pool_empty_only",
    "pool_on_demand",
    "pool_few_types",
    "hpa_at_max",
    "hpa_fixed",
    "hpa_no_request",
    "hpa_and_vpa",
    "no_autoscaler",
]


class Ref(BaseModel):
    kind: str
    namespace: str | None
    name: str


class Advice(BaseModel):
    kind: Kind
    tone: Tone
    title: str
    text: str
    todo: str
    objects: list[Ref]
    more: int = 0
    nodes: list[str] = []  # the nodes it holds
    monthly: float = 0.0  # unused capacity on those nodes, a month


class Autoscaling(BaseModel):
    cluster_id: str
    currency: str
    autoscaler: Autoscaler
    idle_monthly: float
    idle_share: float
    advice: list[Advice]


class Extra(BaseModel):
    """What the advisor reads beyond the cost snapshot. Missing kinds are empty lists."""

    nodepools: list[dict[str, Any]] = []
    vpas: list[dict[str, Any]] = []


def _listed(api: ApiClient, path: str) -> list[dict[str, Any]] | None:
    """None: the cluster does not serve this kind, or KubeiQ may not read it."""
    try:
        return k8s.get_json(api, path, [("limit", "500")]).get("items") or []
    except Exception:
        return None


def read_extra(api: ApiClient) -> Extra:
    """Never raises: a cluster without Karpenter or the VPA simply has none of these."""
    pools = next((found for path in NODEPOOLS if (found := _listed(api, path)) is not None), [])
    return Extra(nodepools=pools, vpas=_listed(api, VPAS) or [])


def _zero(value: Any) -> bool:
    return str(value).strip() in ("0", "0%")


def _matches(selector: dict[str, Any] | None, labels: dict[str, str]) -> bool | None:
    """None: a selector this does not evaluate (expressions), so nothing is claimed."""
    if not selector or selector.get("matchExpressions"):
        return None
    wanted = selector.get("matchLabels") or {}
    return bool(wanted) and all(labels.get(k) == v for k, v in wanted.items())


def _refs(found: list[Ref]) -> tuple[list[Ref], int]:
    unique = list({(r.kind, r.namespace, r.name): r for r in found}.values())
    return unique[:MAX_OBJECTS], max(len(unique) - MAX_OBJECTS, 0)


class _Cluster:
    def __init__(self, priced: Priced) -> None:
        self.priced = priced
        self.idle = {n.name: n.idle * HOURS_PER_MONTH for n in priced.nodes}
        self.raw_pods = {
            (p["metadata"].get("namespace"), p["metadata"].get("name")): p
            for p in priced.snapshot.of("pods")
        }

    def held(self, pods: list[Pod]) -> tuple[list[str], float]:
        nodes = sorted({p.node for p in pods if p.node})
        return nodes, sum(self.idle.get(n, 0.0) for n in nodes)

    def annotations(self, pod: Pod) -> dict[str, str]:
        raw = self.raw_pods.get((pod.namespace, pod.name)) or {}
        return (raw.get("metadata") or {}).get("annotations") or {}


def detect(priced: Priced, extra: Extra) -> Autoscaler:
    if extra.nodepools or any("karpenter.sh/nodepool" in n.labels for n in priced.nodes):
        return "karpenter"
    names = [str(d["metadata"].get("name")) for d in priced.snapshot.of("deployments")]
    if any("cluster-autoscaler" in name for name in names):
        return "cluster_autoscaler"
    return "none"


def _budgets(c: _Cluster) -> list[Advice]:
    never: list[Advice] = []
    for pdb in c.priced.snapshot.of("poddisruptionbudgets"):
        meta, spec, status = (
            pdb.get("metadata") or {},
            pdb.get("spec") or {},
            pdb.get("status") or {},
        )
        expected = int(status.get("expectedPods") or 0)
        if expected == 0 or int(status.get("disruptionsAllowed") or 0) > 0:
            continue
        namespace, name = str(meta.get("namespace")), str(meta.get("name"))
        pods = [
            p
            for p in c.priced.pods
            if p.namespace == namespace and _matches(spec.get("selector"), p.labels)
        ]
        nodes, monthly = c.held(pods)
        least = spec.get("minAvailable")
        always = (
            ("maxUnavailable" in spec and _zero(spec["maxUnavailable"]))
            or str(least) == "100%"
            or (isinstance(least, int) and least >= expected)
        )
        ref = [Ref(kind="PodDisruptionBudget", namespace=namespace, name=name)]
        if always:
            rule = (
                f"maxUnavailable is {spec['maxUnavailable']}"
                if "maxUnavailable" in spec
                else f"minAvailable is {least} and it covers {expected} "
                f"{'pod' if expected == 1 else 'pods'}"
            )
            never.append(
                Advice(
                    kind="pdb_never",
                    tone="blocks",
                    title=f"{name} never lets a pod be moved",
                    text=f"{rule}, so no pod it covers may ever be evicted. Every node that "
                    "runs one of them cannot be drained, by an autoscaler or for an upgrade.",
                    todo="Allow one pod at a time: set maxUnavailable to 1, or run one more "
                    "replica than minAvailable.",
                    objects=ref,
                    nodes=nodes,
                    monthly=monthly,
                )
            )
        else:
            healthy, wanted = status.get("currentHealthy") or 0, status.get("desiredHealthy") or 0
            never.append(
                Advice(
                    kind="pdb_unhealthy",
                    tone="limits",
                    title=f"{name} allows no disruption right now",
                    text=f"{healthy} of its pods are healthy and it needs {wanted}, so none "
                    "may be evicted until the others are ready again.",
                    todo="Find out why its pods are not ready. The nodes are free to go once "
                    "they are.",
                    objects=ref,
                    nodes=nodes,
                    monthly=monthly,
                )
            )
    return never


def _pins(c: _Cluster, autoscaler: Autoscaler) -> list[Advice]:
    found: list[Advice] = []
    pinned: list[Pod] = []
    bare: list[Pod] = []
    local: list[Pod] = []
    for pod in c.priced.pods:
        if not pod.node or pod.namespace in _SYSTEM or pod.phase != "Running":
            continue
        notes = c.annotations(pod)
        if "kubernetes.io/config.mirror" in notes or pod.workload.kind in ("DaemonSet", "Node"):
            continue
        evictable = notes.get(_CA_PIN)
        if notes.get(_KARPENTER_PIN) == "true" or evictable == "false":
            pinned.append(pod)
        elif pod.workload.kind == "Pod":
            bare.append(pod)
        elif evictable != "true":
            volumes = (c.raw_pods.get((pod.namespace, pod.name)) or {}).get("spec", {}).get(
                "volumes"
            ) or []
            if any("emptyDir" in v or "hostPath" in v for v in volumes):
                local.append(pod)

    def owners(pods: list[Pod]) -> tuple[list[Ref], int]:
        return _refs(
            [Ref(kind=p.workload.kind, namespace=p.namespace, name=p.workload.name) for p in pods]
        )

    if pinned:
        nodes, monthly = c.held(pinned)
        objects, more = owners(pinned)
        found.append(
            Advice(
                kind="pinned_pods",
                tone="blocks",
                title=f"{len(pinned)} {'pod is' if len(pinned) == 1 else 'pods are'} marked "
                "not to be moved",
                text=f"They carry {_KARPENTER_PIN}: true or {_CA_PIN}: false. The autoscaler "
                "leaves every node that runs one of them alone.",
                todo="Keep the annotation on pods that really cannot restart, such as a long "
                "batch run, and remove it from the rest.",
                objects=objects,
                more=more,
                nodes=nodes,
                monthly=monthly,
            )
        )
    if bare and autoscaler != "karpenter":
        nodes, monthly = c.held(bare)
        objects, more = owners(bare)
        found.append(
            Advice(
                kind="bare_pods",
                tone="blocks",
                title=f"{len(bare)} {'pod has' if len(bare) == 1 else 'pods have'} no controller",
                text="Nothing would start them again after an eviction, so the Cluster "
                "Autoscaler does not remove the nodes they run on.",
                todo="Run them from a Deployment or a Job, or delete them if they are left over.",
                objects=objects,
                more=more,
                nodes=nodes,
                monthly=monthly,
            )
        )
    if local and autoscaler == "cluster_autoscaler":
        nodes, monthly = c.held(local)
        objects, more = owners(local)
        found.append(
            Advice(
                kind="local_storage",
                tone="limits",
                title=f"{len(local)} pods keep files on their node",
                text="They use emptyDir or hostPath volumes. By default the Cluster "
                "Autoscaler does not remove a node that runs such a pod "
                "(skip-nodes-with-local-storage).",
                todo=f"Where losing those files is fine, annotate the pods with {_CA_PIN}: "
                '"true". Check how your autoscaler is configured first: a managed one may '
                "already ignore this.",
                objects=objects,
                more=more,
                nodes=nodes,
                monthly=monthly,
            )
        )
    kept = [
        n
        for n in c.priced.snapshot.of("nodes")
        if ((n.get("metadata") or {}).get("annotations") or {}).get(_KARPENTER_PIN) == "true"
        or ((n.get("metadata") or {}).get("annotations") or {}).get(_CA_NODE_PIN) == "true"
    ]
    if kept:
        names = sorted(str(n["metadata"]["name"]) for n in kept)
        objects, more = _refs([Ref(kind="Node", namespace=None, name=n) for n in names])
        found.append(
            Advice(
                kind="pinned_nodes",
                tone="blocks",
                title=f"{len(names)} {'node is' if len(names) == 1 else 'nodes are'} marked "
                "to stay",
                text=f"They carry {_KARPENTER_PIN} or {_CA_NODE_PIN}, so the autoscaler never "
                "removes them, empty or not.",
                todo="Remove the annotation from nodes that no longer need it.",
                objects=objects,
                more=more,
                nodes=names,
                monthly=sum(c.idle.get(n, 0.0) for n in names),
            )
        )
    return found


def _pools(c: _Cluster, pools: list[dict[str, Any]]) -> list[Advice]:
    found: list[Advice] = []
    for pool in pools:
        name = str((pool.get("metadata") or {}).get("name"))
        spec = pool.get("spec") or {}
        disruption = spec.get("disruption") or {}
        ref = [Ref(kind="NodePool", namespace=None, name=name)]
        nodes = sorted(
            n.name for n in c.priced.nodes if n.labels.get("karpenter.sh/nodepool") == name
        )
        monthly = sum(c.idle.get(n, 0.0) for n in nodes)

        def advice(
            kind: Kind,
            tone: Tone,
            title: str,
            text: str,
            todo: str,
            ref: list[Ref] = ref,
            nodes: list[str] = nodes,
            monthly: float = monthly,
        ) -> None:
            found.append(
                Advice(
                    kind=kind,
                    tone=tone,
                    title=title,
                    text=text,
                    todo=todo,
                    objects=ref,
                    nodes=nodes,
                    monthly=monthly,
                )
            )

        closed = [b for b in disruption.get("budgets") or [] if _zero(b.get("nodes"))]
        always = [b for b in closed if not b.get("schedule") and not b.get("reasons")]
        if always or disruption.get("consolidateAfter") == "Never":
            advice(
                "pool_never",
                "blocks",
                f"NodePool {name} never consolidates",
                "Its disruption budget allows 0 nodes at all times."
                if always
                else "consolidateAfter is Never.",
                "Allow at least one node at a time, for example a budget of 10%, and keep a "
                "budget of 0 for the hours when nothing should move.",
            )
        elif closed:
            advice(
                "pool_window",
                "info",
                f"NodePool {name} pauses consolidation on a schedule",
                "A disruption budget of 0 nodes applies during a scheduled window or for some "
                "reasons. Outside it Karpenter consolidates as usual.",
                "Nothing to do if the window is what you want.",
            )
        if disruption.get("consolidationPolicy") == "WhenEmpty":
            advice(
                "pool_empty_only",
                "limits",
                f"NodePool {name} removes only empty nodes",
                "consolidationPolicy is WhenEmpty, so Karpenter never moves pods off a node "
                "that is mostly empty to remove it.",
                "Set consolidationPolicy to WhenEmptyOrUnderutilized if the workloads can restart.",
            )
        requirements = ((spec.get("template") or {}).get("spec") or {}).get("requirements") or []
        for requirement in requirements:
            key, values = requirement.get("key"), requirement.get("values") or []
            if requirement.get("operator") != "In":
                continue
            if key == "karpenter.sh/capacity-type" and values == ["on-demand"]:
                advice(
                    "pool_on_demand",
                    "info",
                    f"NodePool {name} uses on-demand nodes only",
                    "Spot capacity costs a fraction of on-demand and can be taken back at "
                    "short notice.",
                    "For workloads that can restart, allow spot as well.",
                )
            if key == "node.kubernetes.io/instance-type" and 0 < len(values) < FEW_TYPES:
                advice(
                    "pool_few_types",
                    "limits",
                    f"NodePool {name} may use {len(values)} instance "
                    f"{'type' if len(values) == 1 else 'types'}",
                    "With so few to choose from Karpenter can rarely find a cheaper node to "
                    "replace one with.",
                    "Allow a family or a range of sizes instead of single types.",
                )
    return found


def _scalers(c: _Cluster, vpas: list[dict[str, Any]]) -> list[Advice]:
    at_max: list[Ref] = []
    fixed: list[Ref] = []
    blind: list[Ref] = []
    both: list[Ref] = []
    requests: dict[tuple[str, str, str], dict[str, bool]] = {}
    for pod in c.priced.pods:
        known = requests.setdefault(
            (pod.namespace, pod.workload.kind, pod.workload.name), {"cpu": True, "memory": True}
        )
        known["cpu"] &= all(k.cpu_request for k in pod.containers)
        known["memory"] &= all(k.memory_request for k in pod.containers)
    sized = {
        (
            str((v.get("metadata") or {}).get("namespace")),
            str(((v.get("spec") or {}).get("targetRef") or {}).get("kind")),
            str(((v.get("spec") or {}).get("targetRef") or {}).get("name")),
        )
        for v in vpas
        if ((v.get("spec") or {}).get("updatePolicy") or {}).get("updateMode", "Auto") != "Off"
    }
    for hpa in c.priced.snapshot.of("horizontalpodautoscalers"):
        meta, spec, status = (
            hpa.get("metadata") or {},
            hpa.get("spec") or {},
            hpa.get("status") or {},
        )
        namespace = str(meta.get("namespace"))
        ref = Ref(kind="HorizontalPodAutoscaler", namespace=namespace, name=str(meta.get("name")))
        target = spec.get("scaleTargetRef") or {}
        key = (namespace, str(target.get("kind")), str(target.get("name")))
        least, most = int(spec.get("minReplicas") or 1), int(spec.get("maxReplicas") or 0)
        if most and least >= most:
            fixed.append(ref)
        elif most and int(status.get("currentReplicas") or 0) >= most <= int(
            status.get("desiredReplicas") or 0
        ):
            at_max.append(ref)
        on = {
            str((m.get("resource") or {}).get("name"))
            for m in spec.get("metrics") or []
            if m.get("type") == "Resource"
            and ((m.get("resource") or {}).get("target") or {}).get("type") == "Utilization"
        }
        has = requests.get(key)
        if has and any(not has.get(resource, True) for resource in on):
            blind.append(ref)
        if key in sized and on & {"cpu", "memory"}:
            both.append(ref)

    def advice(kind: Kind, tone: Tone, refs: list[Ref], title: str, text: str, todo: str) -> Advice:
        objects, more = _refs(refs)
        return Advice(
            kind=kind, tone=tone, title=title, text=text, todo=todo, objects=objects, more=more
        )

    found: list[Advice] = []
    if blind:
        found.append(
            advice(
                "hpa_no_request",
                "blocks",
                blind,
                f"{len(blind)} {'autoscaler' if len(blind) == 1 else 'autoscalers'} cannot "
                "measure what they scale on",
                "They scale on a percentage of the CPU or memory request, and a container of "
                "the workload has no such request. The percentage cannot be worked out, so "
                "they do not scale.",
                "Set the request on every container. Right-Sizing has a value for each.",
            )
        )
    if both:
        found.append(
            advice(
                "hpa_and_vpa",
                "blocks",
                both,
                f"{len(both)} {'workload is' if len(both) == 1 else 'workloads are'} scaled "
                "two ways on the same signal",
                "A HorizontalPodAutoscaler adds pods on CPU or memory use while a "
                "VerticalPodAutoscaler changes the requests that use is measured against. "
                "They work against each other.",
                "Let the HorizontalPodAutoscaler scale on a custom metric, or set the "
                "VerticalPodAutoscaler to recommend only (updateMode: Off).",
            )
        )
    if at_max:
        found.append(
            advice(
                "hpa_at_max",
                "limits",
                at_max,
                f"{len(at_max)} {'autoscaler is' if len(at_max) == 1 else 'autoscalers are'} "
                "at the maximum",
                "It wants more pods than maxReplicas allows, so the workload may be short "
                "of capacity right now.",
                "Raise maxReplicas if the load is real, or look at what is using the CPU.",
            )
        )
    if fixed:
        found.append(
            advice(
                "hpa_fixed",
                "info",
                fixed,
                f"{len(fixed)} {'autoscaler has' if len(fixed) == 1 else 'autoscalers have'} "
                "nothing to decide",
                "minReplicas equals maxReplicas, so the number of pods never changes.",
                "Lower minReplicas to let it scale in when the load is low.",
            )
        )
    return found


_ORDER = {"blocks": 0, "limits": 1, "info": 2}


def advise(cluster_id: str, priced: Priced, extra: Extra) -> Autoscaling:
    c = _Cluster(priced)
    autoscaler = detect(priced, extra)
    advice = [
        *_budgets(c),
        *_pins(c, autoscaler),
        *_pools(c, extra.nodepools),
        *_scalers(c, extra.vpas),
    ]
    compute = priced.compute
    share = priced.idle / compute if compute > 0 else 0.0
    if autoscaler == "none" and share >= IDLE_SHARE and len(priced.nodes) > 1:
        advice.append(
            Advice(
                kind="no_autoscaler",
                tone="info",
                title="KubeiQ found no node autoscaler in this cluster",
                text="No Karpenter and no Cluster Autoscaler run here, so nodes stay however "
                "empty they get. An autoscaler your cloud runs for you (GKE, AKS) does not "
                "show up in the cluster and may still be on.",
                todo="Check the node pool settings in your cloud console.",
                objects=[],
            )
        )
    advice.sort(key=lambda a: (_ORDER[a.tone], -a.monthly, a.title))
    return Autoscaling(
        cluster_id=cluster_id,
        currency=priced.currency,
        autoscaler=autoscaler,
        idle_monthly=priced.idle * HOURS_PER_MONTH,
        idle_share=share,
        advice=advice,
    )
