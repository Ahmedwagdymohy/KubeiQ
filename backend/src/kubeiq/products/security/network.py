"""Findings from the network coverage (``kubeiq/network``): what is open, and what to add.

Only what is certain becomes a finding. A workload whose protection is not known is shown as such
in the Network view, never reported as open.
"""

from collections import defaultdict

from kubeiq.network.models import UNPROTECTED, NetworkCoverage, WorkloadCoverage
from kubeiq.products.security.models import Check, Finding, Severity, Target

INGRESS = Check(tool="kubeiq", id="NET-INGRESS", name="Incoming traffic is not limited")
EGRESS = Check(tool="kubeiq", id="NET-EGRESS", name="Outgoing traffic is not limited")
NAMESPACE = Check(tool="kubeiq", id="NET-NAMESPACE", name="Namespace open to all traffic")
NOT_ENFORCED = Check(tool="kubeiq", id="NET-ENFORCEMENT", name="Network policies are not applied")
MTLS = Check(tool="kubeiq", id="NET-MTLS", name="Plain text is accepted")
CHECK_IDS = {c.id for c in (INGRESS, EGRESS, NAMESPACE, NOT_ENFORCED, MTLS)}


def _finding(
    target: Target,
    checks: list[Check],
    title: str,
    severity: Severity,
    description: str,
    remediation: str,
) -> Finding:
    return Finding(
        key=f"kubeiq:{checks[0].id}:{target.ref}",
        title=title,
        severity=severity,
        category="network",
        target=target,
        checks=checks,
        description=description,
        remediation=remediation,
    )


def _traffic(w: WorkloadCoverage) -> Finding | None:
    into, out = w.ingress.state in UNPROTECTED, w.egress.state in UNPROTECTED
    if not into and not out:
        return None
    target = Target(kind=w.kind, name=w.name, namespace=w.namespace)
    side = "incoming and outgoing" if into and out else "incoming" if into else "outgoing"
    states = {d.state for d, hit in ((w.ingress, into), (w.egress, out)) if hit}
    policies = sorted({*(w.ingress.policies if into else []), *(w.egress.policies if out else [])})
    named = ", ".join(policies)
    if states == {"none"}:
        title = f"No network policy limits {side} traffic"
        why = "No network policy selects its pods, so Kubernetes allows all of it."
    elif states == {"open"}:
        title = f"Its network policies allow all {side} traffic"
        why = f"A rule without conditions lets everything through ({named})."
    elif "partial" in states:
        title = f"Network policies limit {side} traffic of only some of its pods"
        why = f"The policies select a label that not all of its pods carry ({named})."
    else:
        title = f"Nothing limits {side} traffic"
        why = f"One direction has no policy; the other has one that allows everything ({named})."
    if into:
        why += " Any pod in the cluster can connect to it, also one an attacker took over."
    if out:
        why += " It can connect to any address, which makes it easier to move on or send data out."
    return _finding(
        target,
        [c for c, hit in ((INGRESS, into), (EGRESS, out)) if hit],
        title,
        "medium" if into else "low",
        why,
        "Add a NetworkPolicy that selects its pods and lists what may connect to it"
        + (" and what it may reach. Allow DNS (port 53), or names stop resolving" if out else ""),
    )


def _mtls(w: WorkloadCoverage) -> Finding | None:
    if w.mtls is None or w.mtls.state not in ("permissive", "disabled", "partial"):
        return None
    if w.mtls.state == "partial" and w.mtls.source is None:
        return None  # only some pods are meshed: a rollout in progress, not a setting
    by = {
        "workload": "the workload's PeerAuthentication",
        "namespace": "the namespace's PeerAuthentication",
        "mesh": "the mesh-wide PeerAuthentication",
    }.get(w.mtls.source or "", "Istio's default, because no PeerAuthentication sets it")
    said = {
        "permissive": "It accepts plain text beside mutual TLS",
        "disabled": "Mutual TLS is turned off for it",
        "partial": f"Mutual TLS is not the same on all its ports ({w.mtls.note})",
    }[w.mtls.state]
    return _finding(
        Target(kind=w.kind, name=w.name, namespace=w.namespace),
        [MTLS],
        "Mutual TLS is turned off"
        if w.mtls.state == "disabled"
        else "Accepts traffic without mutual TLS",
        "high" if w.mtls.state == "disabled" else "medium",
        f"{said}. This comes from {by}. A caller without an identity in the mesh gets through.",
        "Set the mode to STRICT in a PeerAuthentication for the namespace, once every caller is "
        "part of the mesh",
    )


def _open_namespaces(workloads: list[WorkloadCoverage]) -> list[Finding]:
    by_namespace: dict[str, list[WorkloadCoverage]] = defaultdict(list)
    for w in workloads:
        if w.ingress.state != "exempt":
            by_namespace[w.namespace].append(w)
    findings = []
    for name, found in sorted(by_namespace.items()):
        if any(w.ingress.state not in ("none", "open") for w in found):
            continue
        count = f"all {len(found)} workloads" if len(found) > 1 else "its only workload"
        findings.append(
            _finding(
                Target(kind="Namespace", name=name, namespace=name),
                [NAMESPACE],
                "Every pod in the cluster can connect to this namespace",
                "medium",
                f"No network policy limits what connects to {count} here.",
                "Start with a policy for the namespace that denies incoming traffic by default, "
                "then allow what each workload needs. Try it in a test namespace first: traffic "
                "that no policy allows stops at once",
            )
        )
    return findings


def findings(coverage: NetworkCoverage, cluster: str) -> list[Finding]:
    result = [
        f for w in coverage.workloads for f in (_traffic(w), _mtls(w)) if f is not None
    ] + _open_namespaces(coverage.workloads)
    if coverage.enforcement == "not_enforced" and coverage.policies:
        result.append(
            _finding(
                Target(kind="Cluster", name=cluster),
                [NOT_ENFORCED],
                "Network policies have no effect in this cluster",
                "high",
                f"The cluster has {coverage.policies} network policies, but "
                f"{coverage.plugin} does not apply them, so all traffic is allowed.",
                "Turn on network policies in the network plugin, or use one that applies them",
            )
        )
    return result
