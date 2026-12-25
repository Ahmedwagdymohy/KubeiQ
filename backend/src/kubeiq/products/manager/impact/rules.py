"""What a change means for what surrounds the object, per action and kind."""

from collections.abc import Callable
from typing import Any

from kubeiq.products.manager.impact.models import ImpactQuery, Tone
from kubeiq.products.manager.impact.reading import TIMEOUT, Seen
from kubeiq.products.manager.kube import request, resource_path
from kubeiq.products.manager.resources import label_selector
from kubeiq.relations import resources as convert
from kubeiq.relations.edges import ROUTES, claim_of, pointing_at
from kubeiq.relations.models import Resource

RUNS_PODS = {
    ("apps", "deployments"): "Deployment",
    ("apps", "statefulsets"): "StatefulSet",
    ("apps", "daemonsets"): "DaemonSet",
    ("apps", "replicasets"): "ReplicaSet",
    ("batch", "jobs"): "Job",
}
GATEWAY_GROUP = "gateway.networking.k8s.io"


def rule_for(q: ImpactQuery) -> Callable[[Seen], None] | None:
    if q.action == "drain":
        return _drain if q.key == ("", "nodes") else None
    if q.key in RUNS_PODS:
        return _workload
    return _DELETES.get(q.key) if q.action == "delete" else None


def _count(n: int, one: str, verb: str = "") -> str:
    """ "1 pod stops", "3 pods stop"."""
    many = f"{one}es" if one.endswith("s") else f"{one}s"
    said = f"{n} {one if n == 1 else many}"
    return f"{said} {verb}{'s' if n == 1 else ''}" if verb else said


def _by_ref(refs: list[str]) -> list[Resource]:
    """Workload refs ("Deployment/shop/web") as objects to name, each once."""
    parts = [r.split("/", 2) for r in dict.fromkeys(refs)]
    return [Resource(kind=k, namespace=ns, name=name) for k, ns, name in parts]


def _hosts(r: Resource) -> str | None:
    return r.facts.get("Hosts")


# What deleting or stopping pods means for what reaches them.


def _traffic(seen: Seen, refs: list[str], gone: bool) -> None:
    """Services in front of these pods, and the Ingresses and routes in front of those."""
    services = seen.pointing(refs, {"Service"})
    if not services:
        return
    routes = seen.pointing([s.ref for s in services], {"Ingress", *ROUTES})
    tone: Tone = "danger" if gone else "info"
    then = "stop reaching it" if gone else "send traffic to it"
    seen.say(tone, f"Services that {then}", services)
    if routes:
        seen.say(tone, f"Routes from outside that {then}", routes, _hosts)


def _budgets_do_not_apply(seen: Seen, refs: list[str]) -> None:
    budgets = seen.pointing(refs, {"PodDisruptionBudget"})
    if budgets:
        seen.say(
            "warning",
            "A disruption budget covers these pods. It holds back drains, not this change",
            budgets,
            lambda b: f"asks for {b.facts['Asks for']}",
        )


def _workload(seen: Seen) -> None:
    """Restart, scale or delete something that runs pods."""
    q, kind = seen.q, RUNS_PODS[seen.q.key]
    obj = seen.target()
    meta, spec = obj.get("metadata") or {}, obj.get("spec") or {}
    template = (spec.get("template") or {}).get("metadata") or {}
    me = Resource(
        kind=kind,
        name=q.name,
        namespace=q.namespace,
        claim_templates=[
            (t.get("metadata") or {}).get("name", "")
            for t in spec.get("volumeClaimTemplates") or []
        ],
    )
    # What reaches the workload is found by its template's labels, so it is also found when no
    # pod runs right now.
    stand_in = Resource(
        kind="Pod", name="", namespace=q.namespace, labels=template.get("labels") or {}
    )
    selector = label_selector(spec.get("selector"))
    kinds = ["services", "ingresses", "poddisruptionbudgets", "horizontalpodautoscalers"]
    if me.claim_templates and q.action != "restart":
        kinds.append("persistentvolumeclaims")
    seen.read(
        kinds,
        pods={"label_selector": selector} if selector else None,
        routes=("httproutes", "grpcroutes"),
        extra=[me, stand_in],
    )
    pods = [p.ref for p in seen.pods] + [stand_in.ref]
    current = len(seen.pods) if kind in ("DaemonSet", "Job") else spec.get("replicas", 1)
    left = {"delete": 0, "scale": q.replicas, "restart": current}[q.action]
    left = current if left is None else left
    stops = q.action != "restart" and left == 0

    if q.action == "restart":
        _restart(seen, kind, spec, current)
    elif current > left:
        fewer = current - left
        if not stops:
            seen.say("warning", f"{fewer} of {current} pods {'stops' if fewer == 1 else 'stop'}")
        else:
            all_stop = "Its only pod stops" if current == 1 else f"All {current} pods stop"
            seen.say("danger", all_stop)
    elif left > current:
        seen.say("info", f"{_count(left - current, 'pod')} added to the {current} there now")
    elif q.action == "delete":
        seen.say("info", "It runs no pods now")

    owner = next((o for o in meta.get("ownerReferences") or [] if o.get("controller")), None)
    if owner and q.action != "restart":
        by = [Resource(kind=owner["kind"], name=owner["name"], namespace=q.namespace)]
        undo = "creates it again" if q.action == "delete" else "sets the replicas back"
        seen.say("warning", f"Its owner {undo}", by)
    if q.action == "restart" or stops or current > left:
        _traffic(seen, pods, gone=stops)
    if current > left:
        _budgets_do_not_apply(seen, pods)
    _autoscaler(seen, me, stops)
    if me.claim_templates and (current > left or q.action == "delete"):
        _kept_claims(seen, me, spec, left)


def _restart(seen: Seen, kind: str, spec: dict[str, Any], current: int) -> None:
    strategy = (spec.get("strategy") or spec.get("updateStrategy") or {}).get("type")
    pods = _count(current, "pod")
    if current == 0:
        seen.say("info", "It runs no pods now, so nothing restarts")
    elif strategy == "OnDelete":
        seen.say("warning", f"Its strategy is OnDelete: {pods} change only when you delete them")
    elif strategy == "Recreate":
        seen.say("danger", f"Its strategy is Recreate: {pods} stop before new ones start")
    elif kind == "StatefulSet" and current == 1:
        seen.say("warning", "Its only pod stops before the new one starts")
    else:
        seen.say("info", f"{pods} replaced one by one" if current > 1 else "Its pod is replaced")


def _autoscaler(seen: Seen, me: Resource, stops: bool) -> None:
    if seen.q.action == "restart":
        return
    for found in seen.pointing([me.ref], {"HorizontalPodAutoscaler"}):
        raw = next(
            h for h in seen.items["horizontalpodautoscalers"] if h.metadata.name == found.name
        )
        low = 1 if raw.spec.min_replicas is None else raw.spec.min_replicas
        high = raw.spec.max_replicas
        wanted = seen.q.replicas
        if seen.q.action == "delete":
            seen.say("warning", "Its autoscaler is left with nothing to scale", [found])
        elif stops:
            seen.say("info", "Its autoscaler pauses until the replicas are above 0", [found])
        elif wanted is not None and not low <= wanted <= high:
            text = f"Its autoscaler keeps it between {low} and {high} replicas and will undo this"
            seen.say("warning", text, [found])
        else:
            text = f"Its autoscaler picks the replicas ({low} to {high}) and may change this again"
            seen.say("warning", text, [found])


def _kept_claims(seen: Seen, me: Resource, spec: dict[str, Any], left: int) -> None:
    """A StatefulSet's volume claims stay by default; its retention policy can delete them."""
    deleting = seen.q.action == "delete"
    claims = [
        r
        for r in seen.resources.values()
        if r.kind == "PersistentVolumeClaim"
        and claim_of(r.name, me)
        and (deleting or int(r.name.rsplit("-", 1)[1]) >= left)
    ]
    if not claims:
        return
    policy = spec.get("persistentVolumeClaimRetentionPolicy") or {}
    if policy.get("whenDeleted" if deleting else "whenScaled") == "Delete":
        seen.say("danger", "Its volume claims are deleted too, with their data", claims)
    else:
        seen.say("info", "Its volume claims and their data stay", claims)


# Deleting one object.


def _delete_pod(seen: Seen) -> None:
    q = seen.q
    seen.read(
        ["services", "ingresses", "poddisruptionbudgets"],
        pods={"field_selector": f"metadata.name={q.name}"},
        routes=("httproutes", "grpcroutes"),
    )
    if not seen.pods:
        if "pods" in seen.unchecked:
            return
        seen.say("info", "It is not running, so nothing stops")
        return
    pod = seen.pods[0]
    if pod.owned:
        seen.say("info", "A new pod replaces it, started by", _by_ref([pod.workload]))
    else:
        seen.say("danger", "Nothing starts it again: no controller owns this pod")
    _traffic(seen, [pod.ref], gone=not pod.owned)
    _budgets_do_not_apply(seen, [pod.ref])


def _delete_service(seen: Seen) -> None:
    q = seen.q
    spec = seen.target().get("spec") or {}
    selector = label_selector(spec.get("selector"))
    me = Resource(kind="Service", name=q.name, namespace=q.namespace)
    seen.read(
        ["ingresses"],
        pods={"label_selector": selector} if selector else None,
        routes=("httproutes", "grpcroutes"),
        extra=[me],
    )
    if spec.get("type") == "LoadBalancer":
        seen.say("danger", "Its load balancer and external address are released")
    routes = seen.pointing([me.ref], {"Ingress", *ROUTES})
    if routes:
        seen.say("danger", "Traffic from outside has nowhere to go", routes, _hosts)
    if seen.pods:
        workloads = _by_ref([p.workload for p in seen.pods])
        seen.say("warning", "These are no longer reachable by its name", workloads)


def _delete_config(seen: Seen) -> None:
    """A ConfigMap or a Secret. The object itself is not read, so no value is either."""
    q = seen.q
    secret = q.resource == "secrets"
    kind = "Secret" if secret else "ConfigMap"
    me = Resource(kind=kind, name=q.name, namespace=q.namespace)
    seen.read(
        ["ingresses"] if secret else [],
        pods={},
        routes=("gateways",) if secret else (),
        extra=[me],
    )
    pointing = set(pointing_at(seen.edges, [me.ref], {"Pod"}))
    users = [p for p in seen.pods if p.ref in pointing or (secret and q.name in p.pull_secrets)]
    if users:
        text = f"{_count(len(users), 'pod', 'use')} it. Running ones go on, new ones may not start"
        seen.say("danger", text, _by_ref([p.workload for p in users]))
    tls = seen.pointing([me.ref], {"Ingress", "Gateway"})
    if tls:
        seen.say("danger", "HTTPS uses it as a certificate", tls, _hosts)


def _delete_claim(seen: Seen) -> None:
    q = seen.q
    spec = seen.target().get("spec") or {}
    me = Resource(kind="PersistentVolumeClaim", name=q.name, namespace=q.namespace)
    seen.read([], pods={}, extra=[me])
    # A claim points at the pods that mount it.
    mounted = {e.target for e in seen.edges if e.source == me.ref}
    users = [p for p in seen.pods if p.ref in mounted]
    if users:
        text = f"{_count(len(users), 'pod', 'mount')} it. The claim is deleted once none does"
        seen.say("warning", text, _by_ref([p.workload for p in users]))
    if volume := spec.get("volumeName"):
        try:
            path = resource_path("", "v1", "persistentvolumes", None, volume)
            found = request(seen.api, "GET", path, timeout=TIMEOUT)
            policy = (found.get("spec") or {}).get("persistentVolumeReclaimPolicy")
        except Exception:
            seen.unchecked.append("what happens to its volume")
            return
        if policy == "Delete":
            seen.say("danger", "Its volume is deleted with it, and the data is lost")
        elif policy:
            seen.say("info", "Its volume and the data stay in the cluster's storage")


def _delete_autoscaler(seen: Seen) -> None:
    ref = (seen.target().get("spec") or {}).get("scaleTargetRef") or {}
    about = [
        Resource(kind=ref.get("kind", ""), name=ref.get("name", ""), namespace=seen.q.namespace)
    ]
    seen.say("warning", "This keeps its current replicas and no longer scales with load", about)


def _delete_selecting(seen: Seen) -> None:
    """A disruption budget or a network policy: the pods it covers lose it."""
    spec = seen.target().get("spec") or {}
    budget = seen.q.resource == "poddisruptionbudgets"
    chosen = spec.get("selector" if budget else "podSelector")
    if chosen is None:
        return
    selector = label_selector(chosen)
    seen.read([], pods={"label_selector": selector} if selector else {})
    if seen.pods:
        loses = "drains may stop them all at once" if budget else "its traffic rules end"
        text = f"{_count(len(seen.pods), 'pod')} no longer covered: {loses}"
        seen.say("warning", text, _by_ref([p.workload for p in seen.pods]))


def _delete_route(seen: Seen) -> None:
    obj = seen.target()
    if seen.q.group == GATEWAY_GROUP:
        route = convert.http_route(obj)
        hosts, services = route.facts.get("Hosts"), route.refs["Service"]
    else:
        rules = (obj.get("spec") or {}).get("rules") or []
        hosts = ", ".join(dict.fromkeys(r["host"] for r in rules if r.get("host")))
        backends = [
            p.get("backend") or {} for r in rules for p in (r.get("http") or {}).get("paths") or []
        ]
        backends.append((obj.get("spec") or {}).get("defaultBackend") or {})
        services = list(dict.fromkeys(b["service"]["name"] for b in backends if b.get("service")))
    about = []
    for name in services:
        namespace, _, short = name.rpartition("/")
        about.append(Resource(kind="Service", name=short, namespace=namespace or seen.q.namespace))
    where = f" on {hosts}" if hosts else ""
    seen.say("danger", f"Traffic from outside{where} no longer reaches", about)


def _delete_gateway(seen: Seen) -> None:
    me = Resource(kind="Gateway", name=seen.q.name, namespace=seen.q.namespace)
    seen.read([], routes=("httproutes", "grpcroutes"), extra=[me])
    routes = seen.pointing([me.ref], ROUTES)
    if routes:
        seen.say("danger", "These routes lose their way in", routes, _hosts)


def _delete_cronjob(seen: Seen) -> None:
    active = (seen.target().get("status") or {}).get("active") or []
    if active:
        seen.say("danger", _count(len(active), "running Job", "stop"))
    seen.say("info", "Its finished Jobs and their logs are deleted too")


def _delete_namespace(seen: Seen) -> None:
    inside = Seen(seen.api, seen.q.model_copy(update={"namespace": seen.q.name}), seen.readable)
    names = ["services", "ingresses", "persistentvolumeclaims"]
    inside.read(names, pods={})
    counts = [_count(len(inside.pods), "pod")] if inside.pods else []
    words = ["Service", "Ingress", "volume claim"]
    for name, word in zip(names, words, strict=True):
        if inside.items[name]:
            counts.append(_count(len(inside.items[name]), word))
    seen.unchecked += inside.unchecked
    listed = f": {', '.join(counts)}" if counts else ""
    seen.say("danger", f"Everything in it is deleted{listed}")


def _delete_definition(seen: Seen) -> None:
    seen.say("danger", "Every object of this kind in the cluster is deleted too")


_DELETES: dict[tuple[str, str], Callable[[Seen], None]] = {
    ("", "pods"): _delete_pod,
    ("", "services"): _delete_service,
    ("", "configmaps"): _delete_config,
    ("", "secrets"): _delete_config,
    ("", "persistentvolumeclaims"): _delete_claim,
    ("", "namespaces"): _delete_namespace,
    ("batch", "cronjobs"): _delete_cronjob,
    ("autoscaling", "horizontalpodautoscalers"): _delete_autoscaler,
    ("policy", "poddisruptionbudgets"): _delete_selecting,
    ("networking.k8s.io", "networkpolicies"): _delete_selecting,
    ("networking.k8s.io", "ingresses"): _delete_route,
    (GATEWAY_GROUP, "httproutes"): _delete_route,
    (GATEWAY_GROUP, "grpcroutes"): _delete_route,
    (GATEWAY_GROUP, "gateways"): _delete_gateway,
    ("apiextensions.k8s.io", "customresourcedefinitions"): _delete_definition,
}


def _drain(seen: Seen) -> None:
    """KubeiQ cordons the node and evicts its pods once; a budget can refuse an eviction."""
    seen.read(
        ["services", "poddisruptionbudgets"],
        pods={"field_selector": f"spec.nodeName={seen.q.name}"},
    )
    moving = [p for p in seen.pods if p.evictable and p.owned]
    lost = [p for p in seen.pods if p.evictable and not p.owned]
    staying = [p for p in seen.pods if not p.evictable]
    if lost:
        text = f"{_count(len(lost), 'pod', 'stop')} for good: no controller starts another"
        seen.say("danger", text, _by_ref([p.ref for p in lost]))
    held: list[Resource] = []
    details: dict[str, str] = {}
    kept: set[str] = set()
    going = {p.ref for p in moving + lost}
    for budget in seen.pointing(sorted(going), {"PodDisruptionBudget"}):
        covered = [e.target for e in seen.edges if e.source == budget.ref and e.target in going]
        allowed = int(budget.facts.get("Disruptions allowed", "0"))
        if allowed >= len(covered):
            continue
        held.append(budget)
        kept |= set(covered[allowed:])
        details[budget.ref] = (
            f"asks for {budget.facts['Asks for']}, allows {allowed} of {len(covered)} now"
        )
    if held:
        kept_pods = _count(len(kept), "pod", "stay")
        text = f"Disruption budgets block part of this: {kept_pods} on the node for now"
        seen.say("danger", text, held, lambda b: details[b.ref])
    if leaving := [p for p in moving if p.ref not in kept]:
        text = f"{_count(len(leaving), 'pod', 'stop')} here. New ones need room on other nodes"
        seen.say("warning", text, _by_ref([p.workload for p in moving]))
    services = seen.pointing(sorted(going), {"Service"})
    if services:
        seen.say("info", "Services have fewer pods until the new ones are ready", services)
    if staying:
        text = f"{_count(len(staying), 'DaemonSet or static pod', 'stay')} on the node"
        seen.say("info", text)
