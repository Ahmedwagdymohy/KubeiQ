"""From an alert's labels to a cluster, namespace and workload, and back from a scan's
incidents to the alert. Labels come from outside: they are only ever compared, never used to
build a path, a selector or a query for the cluster."""

import re
from collections.abc import Iterable
from dataclasses import dataclass

from kubeiq.intake.models import Mapping, Rule, SourceScope, Target, is_name, is_namespace

_KINDS = {
    "deployment": "Deployment",
    "statefulset": "StatefulSet",
    "daemonset": "DaemonSet",
    "cronjob": "CronJob",
    "job_name": "Job",
    "pod": "Pod",
    "exported_pod": "Pod",
}
# What a workload's kind adds to its name to name a pod. Kubernetes picks the random part from
# letters and digits that spell no words.
_RANDOM = "[bcdfghjklmnpqrstvwxz2456789]"
_POD_SUFFIX = {
    "Deployment": re.compile(rf"-{_RANDOM}{{1,10}}-{_RANDOM}{{5}}"),
    "ReplicaSet": re.compile(rf"-{_RANDOM}{{5}}"),
    "DaemonSet": re.compile(rf"-{_RANDOM}{{5}}"),
    "Job": re.compile(rf"(-\d+)?-{_RANDOM}{{5}}"),
    "StatefulSet": re.compile(r"-\d+"),
    "CronJob": re.compile(rf"-\d+(-{_RANDOM}{{5}})?"),
}


@dataclass(frozen=True)
class ClusterNames:
    """A cluster this source may use, by every name people give it."""

    id: str
    names: frozenset[str]  # lower case


def pod_stem(name: str) -> str:
    """What a pod's name says about its workload, without the part Kubernetes adds: the same for
    every pod of a Deployment. Only for telling repeats apart; it may cut too much or too little."""
    return re.sub(rf"(?:-{_RANDOM}{{6,10}})?-{_RANDOM}{{5}}$|-\d+$", "", name) or name


class NoMatchError(Exception):
    """Says in one sentence why an alert could not be matched, for the source's page."""


def _first(labels: dict[str, str], wanted: Iterable[str]) -> tuple[str, str] | None:
    for name in wanted:
        if value := labels.get(name.lower(), "").strip():
            return name, value
    return None


def _rule(labels: dict[str, str], rules: list[Rule]) -> Rule | None:
    for rule in rules:
        if labels.get(rule.label.lower(), "").strip().lower() == rule.value.lower():
            return rule
    return None


def _cluster(
    labels: dict[str, str], mapping: Mapping, rule: Rule | None, clusters: list[ClusterNames]
) -> str:
    if rule and rule.cluster_id:
        if any(c.id == rule.cluster_id for c in clusters):
            return rule.cluster_id
        raise NoMatchError("The rule's cluster is no longer in a project")
    found = _first(labels, mapping.cluster)
    if found is None:
        if len(clusters) == 1:
            return clusters[0].id  # there is only one it can be
        raise NoMatchError(
            f"No label names the cluster (looked for {', '.join(mapping.cluster)}), "
            "and this source covers several"
        )
    label, value = found
    matches = [c.id for c in clusters if value.lower() in c.names]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise NoMatchError(f"{label} is '{value[:80]}', a name several clusters share. Add a rule")
    raise NoMatchError(f"{label} is '{value[:80]}', which is not a cluster of this source")


def find_target(
    raw: dict[str, str],
    mapping: Mapping,
    scopes: list[SourceScope],
    clusters: list[ClusterNames],
    nodes: bool = False,
) -> Target:
    """What the alert is about. Raises ``NoMatchError`` rather than guess: a wrong guess would
    show a diagnosis under an alert it does not explain. ``clusters`` are the source's own.
    ``nodes``: an alert may be about a node, which no namespace names."""
    if not clusters:
        raise NoMatchError("None of this source's clusters is in a project any more")
    labels = {name.lower(): value for name, value in raw.items()}
    rule = _rule(labels, mapping.rules)
    cluster_id = _cluster(labels, mapping, rule, clusters)

    allowed = next((s.namespaces for s in scopes if s.cluster_id == cluster_id), None)
    namespace = rule.namespace if rule else None
    if namespace is None:
        found = _first(labels, mapping.namespace)
        if found is None and nodes and allowed == []:
            return Target(cluster_id=cluster_id, namespace=None)
        if found is None:
            raise NoMatchError(
                f"No label names the namespace (looked for {', '.join(mapping.namespace)}). "
                "KubeiQ does not scan a whole cluster for an alert"
            )
        if not is_namespace(found[1]):
            raise NoMatchError(f"{found[0]} is not a valid namespace name")
        namespace = found[1]
    if allowed is None or (allowed and namespace not in allowed):
        raise NoMatchError(f"Namespace {namespace} is outside what this source covers")

    target = Target(cluster_id=cluster_id, namespace=namespace)
    if rule and rule.workload:
        target.name = rule.workload
    elif found := _first(labels, mapping.workload):
        if not is_name(found[1]):
            raise NoMatchError(f"{found[0]} is not a valid workload name")
        target.name, target.kind = found[1], _KINDS.get(found[0].lower())
    return target


def about(target: Target, workload: str, affected: Iterable[str] = ()) -> bool:
    """Is this incident (``Deployment/shop/payment``) the thing the alert names?"""
    parts = workload.split("/")
    if len(parts) != 3 or parts[1] != target.namespace:
        return False
    if target.name is None:
        return True
    kind, _, name = parts
    if name == target.name and target.kind in (None, kind):
        return True
    named = [target.kind] if target.kind else ["Pod", "Job", "Service", "ReplicaSet"]
    if any(f"{k}/{target.namespace}/{target.name}" in affected for k in named):
        return True
    # A pod that is gone by now, or a CronJob's Job: its name still says whose it is.
    if target.kind not in (None, "Pod", "Job") or not target.name.startswith(f"{name}-"):
        return False
    suffix = _POD_SUFFIX.get(kind)
    return bool(suffix and suffix.fullmatch(target.name[len(name) :]))
