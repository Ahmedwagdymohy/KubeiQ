"""Work out each workload's coverage from what was read."""

from kubernetes.client import ApiClient

from kubeiq.network import calico, istio, policies
from kubeiq.network.collect import NetworkState, PodFacts, WorkloadFacts, collect
from kubeiq.network.models import (
    Direction,
    Mtls,
    NetworkCoverage,
    Traffic,
    WorkloadCoverage,
)

_HOST_NETWORK = "Uses the node's network, which network policies do not cover"
_COMBINED = "Kubernetes and Calico policies both apply; KubeiQ does not work out their sum"


def _calico_for(
    state: NetworkState, direction: str, namespace: str, labels: dict[str, str]
) -> tuple[list[calico.CalicoPolicy], bool]:
    """The Calico policies that select a pod, and whether another one might."""
    found, unsure = [], state.calico is None
    ns_labels = state.namespaces.get(namespace)
    full = calico.pod_labels(namespace, labels)
    names = None if ns_labels is None else calico.namespace_labels(namespace, ns_labels)
    for policy in state.calico or []:
        if direction not in policy.types():
            continue
        selected = policy.selects(namespace, full, names)
        unsure = unsure or selected is None
        if selected:
            found.append(policy)
    return found, unsure


def _combine(kubernetes: Traffic, own: Traffic) -> Traffic:
    """Kubernetes' and Calico's verdicts for a pod that both select."""
    if kubernetes == own == "denied":
        return "denied"
    return "unknown" if {"open", "unknown"} & {kubernetes, own} else "limited"


def _direction(
    state: NetworkState, direction: str, namespace: str, labels: dict[str, str]
) -> Direction:
    if state.policies is None:
        return Direction(state="unknown", note="KubeiQ could not read the network policies")
    selecting = [p for p in state.policies if direction in p.types and p.selects(namespace, labels)]
    verdict = policies.verdict(selecting, direction)
    names = [p.name for p in selecting]
    theirs, unsure = _calico_for(state, direction, namespace, labels)
    note = None
    if theirs:
        own = calico.verdict(theirs, direction)
        names += sorted({p.label for p in theirs})
        if selecting:
            verdict = _combine(verdict, own)
            note = _COMBINED if verdict == "unknown" else None
        else:
            verdict = own
            if own == "unknown":
                note = "A Calico policy hands over to another tier, which KubeiQ does not follow"
    if verdict in ("none", "open"):
        # Something KubeiQ cannot judge might still limit it. Never call that open.
        other = state.other.get(namespace) or state.other.get(None)
        if unsure:
            note = "A Calico policy may apply, but KubeiQ could not read or understand it"
        elif other:
            note = other[0].upper() + other[1:]
        if unsure or other:
            verdict = "unknown"
    return Direction(state=verdict, policies=names, note=note)


def _together(found: list[Direction]) -> Direction:
    """One verdict for the pods of a workload. They can differ: a policy may select a label only
    some of them carry."""
    first = found[0]
    if all(d.state == first.state for d in found):
        return first
    names = sorted({name for d in found for name in d.policies})
    states = {d.state for d in found}
    if "unknown" in states:
        return Direction(state="unknown", policies=names, note="Its pods are covered differently")
    if states <= {"none", "open"}:
        return Direction(state="open", policies=names)
    if states & {"none", "open"}:
        return Direction(
            state="partial", policies=names, note="Policies cover only some of its pods"
        )
    return Direction(state="limited", policies=names)


def _mtls(state: NetworkState, workload: WorkloadFacts, pods: list[PodFacts]) -> Mtls:
    if not pods:
        return Mtls(state="unknown", note="It has no running pods to tell whether it is meshed")
    inside = {bool(p.mesh) for p in pods}
    if inside == {False}:
        return Mtls(state="outside", note="Its pods are not part of the mesh")
    if len(inside) == 2:
        return Mtls(state="partial", note="Only some of its pods are part of the mesh")
    if state.peer_authentications is None:
        return Mtls(state="unknown", note="KubeiQ may not read Istio's PeerAuthentications")
    return istio.effective(
        state.peer_authentications, state.istio_root, workload.namespace, pods[0].labels
    )


def evaluate(state: NetworkState) -> NetworkCoverage:
    in_namespace: dict[str, list[PodFacts]] = {}
    for pod in state.pods:
        in_namespace.setdefault(pod.namespace, []).append(pod)
    alone = [
        WorkloadFacts(
            kind="Pod",
            name=p.name,
            namespace=p.namespace,
            labels=p.labels,
            host_network=p.host_network,
        )
        for p in state.pods
        if not p.owned
    ]
    workloads: list[WorkloadCoverage] = []
    for w in [*state.workloads, *alone]:
        if w.kind == "Pod":
            pods = [p for p in in_namespace[w.namespace] if p.name == w.name]
        else:
            pods = [
                p
                for p in in_namespace.get(w.namespace, [])
                if p.owned and w.selector and w.selector.items() <= p.labels.items()
            ]
        if w.host_network:
            ingress = egress = Direction(state="exempt", note=_HOST_NETWORK)
        else:
            # What runs decides; the template speaks for a workload without pods.
            unique = {tuple(sorted(p.labels.items())) for p in pods}
            labels = [dict(pairs) for pairs in sorted(unique)] or [w.labels]
            ingress, egress = (
                _together([_direction(state, d, w.namespace, each) for each in labels])
                for d in ("Ingress", "Egress")
            )
        workloads.append(
            WorkloadCoverage(
                kind=w.kind,
                name=w.name,
                namespace=w.namespace,
                ingress=ingress,
                egress=egress,
                mtls=_mtls(state, w, pods) if state.istio else None,
            )
        )
    workloads.sort(key=lambda w: (w.namespace, w.name, w.kind))
    return NetworkCoverage(
        enforcement=state.enforcement,
        plugin=state.plugin,
        enforcement_note=state.enforcement_note,
        policies=len(state.policies or []) + len(state.calico or []),
        calico=state.calico_installed,
        istio=state.istio,
        workloads=workloads,
        missing=state.missing,
    )


def coverage(api: ApiClient, namespace: str | None = None) -> NetworkCoverage:
    """The coverage of one namespace's workloads, or of the whole cluster's."""
    return evaluate(collect(api, namespace))
