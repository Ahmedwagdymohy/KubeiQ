"""Curated views for popular custom resources (ADR 0058).

A custom resource shows as raw columns and YAML unless someone who knows it says what matters.
This is that knowledge for cert-manager, KEDA, Karpenter, Gateway API and Argo Rollouts: one
entry per kind in ``VIEWS``. An entry names the columns of the list and has one function that
reads an object into a status, facts, conditions in plain words and links to related objects.
The list and the overview tab are both built from that one reading, so they never disagree.

A kind is only offered when the cluster serves it (see ``discovery``). Everything here is read
from the object: no extra access, nothing written. Text the object carries (condition messages)
is the cluster's own and is shown as text, cut to a bounded length.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from kubernetes.client import ApiClient
from pydantic import BaseModel, Field

from kubeiq.clusters.kube import request, resource_path

Tone = Literal["ok", "warning", "bad", "done"]
State = Literal["ok", "bad", "waiting"]
MAX_TEXT = 400
MAX_LIST = 8  # values shown of a long list (DNS names, backends)
EXPIRES_SOON_DAYS = 14


class Fact(BaseModel):
    label: str
    value: str


class Related(BaseModel):
    """An object this one depends on, as a link in Cluster Manager."""

    label: str  # "Issuer", "Secret", "Backend"
    group: str
    version: str
    resource: str
    namespace: str | None
    name: str


class Explained(BaseModel):
    """A condition in plain words, next to what the cluster itself says."""

    type: str
    state: State
    text: str
    message: str | None = None
    since: str | None = None


class Curated(BaseModel):
    status: str
    tone: Tone
    summary: str  # one sentence: what state the object is in, and why
    facts: list[Fact] = Field(default_factory=list)
    conditions: list[Explained] = Field(default_factory=list)
    related: list[Related] = Field(default_factory=list)


Context = dict[str, Any]


@dataclass(frozen=True)
class View:
    columns: tuple[str, ...]  # facts shown as list columns, after Name and Status
    read: Callable[[dict[str, Any], Context], Curated]
    # What a list needs besides the objects, fetched once (KEDA reads its autoscalers).
    context: Callable[[ApiClient, str | None], Context] | None = None


# --- helpers ---


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _text(value: Any, limit: int = MAX_TEXT) -> str:
    text = " ".join(str(value).split()) if value is not None else ""
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _some(values: list[str], limit: int = MAX_LIST) -> str:
    shown = ", ".join(values[:limit])
    return f"{shown} and {len(values) - limit} more" if len(values) > limit else shown


def _time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def _days(seconds: float) -> str:
    days = int(abs(seconds) // 86400)
    if days >= 2:
        return f"{days} days"
    hours = int(abs(seconds) // 3600)
    return f"{hours} hours" if hours >= 2 else "less than 2 hours"


def when(value: Any, now: datetime) -> str:
    """A date with how far away it is: "2027-03-01 (in 60 days)"."""
    at = _time(value)
    if at is None:
        return ""
    gap = (at - now).total_seconds()
    return f"{at.date().isoformat()} ({'in ' + _days(gap) if gap >= 0 else _days(gap) + ' ago'})"


def _version(obj: dict[str, Any]) -> str:
    return str(obj.get("apiVersion", "")).rpartition("/")[2] or "v1"


def _namespace(obj: dict[str, Any]) -> str | None:
    namespace = _dict(obj.get("metadata")).get("namespace")
    return namespace if isinstance(namespace, str) else None


def _condition(conditions: Any, kind: str) -> dict[str, Any]:
    return next((c for c in _list(conditions) if _dict(c).get("type") == kind), {})


def _is(conditions: Any, kind: str) -> bool | None:
    status = _condition(conditions, kind).get("status")
    return None if status not in ("True", "False") else status == "True"


# What each condition means: (good status, when it holds, when it does not).
Meaning = tuple[str, str, str]


def explain(conditions: Any, meanings: dict[str, Meaning], prefix: str = "") -> list[Explained]:
    """Conditions in plain words. One the registry does not know keeps its own name and words."""
    out = []
    for raw in _list(conditions)[:12]:
        c = _dict(raw)
        kind, status = str(c.get("type", "")), c.get("status")
        if not kind:
            continue
        good, yes, no = meanings.get(kind, ("True", "", ""))
        if status not in ("True", "False"):
            state: State = "waiting"
            text = "Not known yet"
        elif status == good:
            state, text = "ok", yes
        else:
            state, text = "bad", no
        # A condition that only reports progress is not a failure when it is not set.
        if state == "bad" and not no:
            state = "waiting"
        said = " ".join(
            part for part in (_text(c.get("reason"), 80), _text(c.get("message"))) if part
        )
        out.append(
            Explained(
                type=f"{prefix}{kind}",
                state=state,
                text=text or ("Yes" if status == "True" else "No"),
                message=said or None,
                since=c.get("lastTransitionTime")
                if isinstance(c.get("lastTransitionTime"), str)
                else None,
            )
        )
    return out


def _why(conditions: Any, kind: str) -> str:
    """The cluster's own reason a condition does not hold."""
    c = _condition(conditions, kind)
    return _text(c.get("message") or c.get("reason") or "")


def _link(
    label: str, group: str, version: str, resource: str, namespace: str | None, name: Any
) -> list[Related]:
    if not isinstance(name, str) or not name:
        return []
    return [
        Related(
            label=label,
            group=group,
            version=version,
            resource=resource,
            namespace=namespace,
            name=name,
        )
    ]


def _facts(*pairs: tuple[str, Any]) -> list[Fact]:
    return [
        Fact(label=label, value=_text(value)) for label, value in pairs if value not in ("", None)
    ]


# --- cert-manager ---

_CERTIFICATE: dict[str, Meaning] = {
    "Ready": (
        "True",
        "The certificate is issued, and the Secret holds it",
        "The certificate is not issued, or the one in the Secret is no longer valid",
    ),
    "Issuing": (
        "False",
        "No issuance is in progress",
        "cert-manager is asking for a new certificate",
    ),
}
_ISSUER: dict[str, Meaning] = {
    "Ready": (
        "True",
        "The issuer can sign certificates",
        "The issuer cannot sign certificates, so the ones that use it stay not ready",
    ),
}


def _issuer_resource(kind: Any) -> str:
    return "clusterissuers" if kind == "ClusterIssuer" else "issuers"


def certificate(obj: dict[str, Any], context: Context) -> Curated:
    now: datetime = context.get("now") or datetime.now(UTC)
    spec, status = _dict(obj.get("spec")), _dict(obj.get("status"))
    conditions = status.get("conditions")
    ready = _is(conditions, "Ready")
    expires = _time(status.get("notAfter"))
    issuer = _dict(spec.get("issuerRef"))
    issuer_kind = issuer.get("kind") or "Issuer"
    left = (expires - now).total_seconds() if expires else None

    if left is not None and left < 0:
        name, tone = "Expired", "bad"
        summary = f"The certificate expired {_days(left)} ago and was not renewed."
    elif not ready:
        name, tone = "Not ready", "bad" if ready is False else "warning"
        summary = "The certificate is not issued yet."
    elif left is not None and left < EXPIRES_SOON_DAYS * 86400:
        name, tone = "Expires soon", "warning"
        summary = f"The certificate is valid, but expires in {_days(left)}."
    else:
        name, tone = "Ready", "ok"
        summary = "The certificate is issued and valid."
    why = _why(conditions, "Ready") if not ready else ""
    if tone != "ok" and _is(conditions, "Issuing"):
        why = _why(conditions, "Issuing") or why
    if why and tone != "ok":
        summary += f" cert-manager says: {why}"

    namespace = _namespace(obj)
    issuer_namespace = None if issuer_kind == "ClusterIssuer" else namespace
    external = bool(issuer.get("group")) and issuer.get("group") != "cert-manager.io"
    return Curated(
        status=name,
        tone=tone,
        summary=summary,
        facts=_facts(
            ("Expires", when(status.get("notAfter"), now)),
            ("Renews", when(status.get("renewalTime"), now)),
            ("Issuer", f"{issuer_kind} {issuer.get('name', '')}".strip() if issuer else ""),
            ("Secret", spec.get("secretName")),
            (
                "Names",
                _some([str(n) for n in _list(spec.get("dnsNames"))]) or spec.get("commonName"),
            ),
            ("Valid from", when(status.get("notBefore"), now)),
            ("Why not ready", why if tone == "bad" else ""),
        ),
        conditions=explain(conditions, _CERTIFICATE),
        related=[
            *(
                []
                if external
                else _link(
                    "Issuer",
                    "cert-manager.io",
                    _version(obj),
                    _issuer_resource(issuer_kind),
                    issuer_namespace,
                    issuer.get("name"),
                )
            ),
            *_link("Secret", "", "v1", "secrets", namespace, spec.get("secretName")),
        ],
    )


_ISSUER_TYPES = {
    "acme": "ACME",
    "ca": "CA",
    "selfSigned": "Self-signed",
    "vault": "Vault",
    "venafi": "Venafi",
}


def issuer(obj: dict[str, Any], context: Context) -> Curated:
    spec, status = _dict(obj.get("spec")), _dict(obj.get("status"))
    conditions = status.get("conditions")
    ready = _is(conditions, "Ready")
    kind = next((label for key, label in _ISSUER_TYPES.items() if key in spec), "Other")
    acme, ca = _dict(spec.get("acme")), _dict(spec.get("ca"))
    why = "" if ready else _why(conditions, "Ready")
    summary = (
        "The issuer can sign certificates."
        if ready
        else "The issuer cannot sign certificates yet."
        + (f" cert-manager says: {why}" if why else "")
    )
    # A ClusterIssuer's Secret lives in cert-manager's own namespace, which the object does not say.
    namespace = _namespace(obj)
    return Curated(
        status="Ready" if ready else "Not ready",
        tone="ok" if ready else ("bad" if ready is False else "warning"),
        summary=summary,
        facts=_facts(
            ("Type", kind),
            ("Server", acme.get("server")),
            ("Account email", acme.get("email")),
            ("CA Secret", ca.get("secretName")),
            ("Why not ready", why),
        ),
        conditions=explain(conditions, _ISSUER),
        related=_link("CA Secret", "", "v1", "secrets", namespace, ca.get("secretName"))
        if namespace
        else [],
    )


# --- KEDA ---

_SCALED_OBJECT: dict[str, Meaning] = {
    "Ready": (
        "True",
        "KEDA can read every trigger and manages the autoscaler",
        "KEDA cannot scale this workload: a trigger or the target is wrong",
    ),
    "Active": (
        "True",
        "A trigger is over its threshold, so the workload is scaled out",
        "No trigger is over its threshold, so the workload is at its minimum",
    ),
    "Fallback": (
        "False",
        "Triggers answer, so no fallback replica count is used",
        "A trigger keeps failing, so the fallback replica count is used",
    ),
    "Paused": ("False", "Scaling is not paused", "Scaling is paused by an annotation"),
}


def keda_context(api: ApiClient, namespace: str | None) -> Context:
    """Replica counts live on the autoscaler KEDA creates, not on the ScaledObject."""
    found: dict[tuple[str, str], tuple[int, int]] = {}
    try:
        path = resource_path("autoscaling", "v2", "horizontalpodautoscalers", namespace)
        body = request(api, "GET", path, query=[("limit", 500)])
    except Exception:  # no access to autoscalers: the columns stay empty
        return {"autoscalers": found}
    for item in _list(body.get("items")):
        meta, status = _dict(item.get("metadata")), _dict(item.get("status"))
        key = (str(meta.get("namespace", "")), str(meta.get("name", "")))
        found[key] = (
            int(status.get("currentReplicas") or 0),
            int(status.get("desiredReplicas") or 0),
        )
    return {"autoscalers": found}


def scaled_object(obj: dict[str, Any], context: Context) -> Curated:
    spec, status = _dict(obj.get("spec")), _dict(obj.get("status"))
    meta = _dict(obj.get("metadata"))
    conditions = status.get("conditions")
    ready, active = _is(conditions, "Ready"), _is(conditions, "Active")
    paused, fallback = _is(conditions, "Paused"), _is(conditions, "Fallback")
    target = _dict(spec.get("scaleTargetRef"))
    target_kind = target.get("kind") or "Deployment"
    triggers = [
        str(_dict(t).get("type", "")) for t in _list(spec.get("triggers")) if _dict(t).get("type")
    ]
    namespace = _namespace(obj)
    autoscaler = status.get("hpaName") or f"keda-hpa-{meta.get('name', '')}"
    known: dict[tuple[str, str], tuple[int, int]] = context.get("autoscalers") or {}
    replicas = known.get((namespace or "", str(autoscaler)))
    low = spec.get("minReplicaCount", 0)
    high = spec.get("maxReplicaCount", 100)

    if ready is False:
        name, tone = "Not ready", "bad"
        summary = "KEDA cannot scale this workload."
        if why := _why(conditions, "Ready"):
            summary += f" KEDA says: {why}"
    elif paused:
        name, tone, summary = "Paused", "warning", "Scaling is paused by an annotation."
    elif fallback:
        name, tone = "Fallback", "warning"
        summary = "A trigger keeps failing, so the fallback replica count is used."
    elif ready is None:
        name, tone, summary = "Starting", "warning", "KEDA has not reported on this object yet."
    elif active:
        name, tone = "Active", "ok"
        summary = "A trigger is over its threshold, so the workload is scaled out."
    else:
        name, tone = "Idle", "ok"
        summary = "No trigger is over its threshold, so the workload is at its minimum."

    apps = {"Deployment": "deployments", "StatefulSet": "statefulsets"}
    return Curated(
        status=name,
        tone=tone,
        summary=summary,
        facts=_facts(
            ("Target", f"{target_kind} {target.get('name', '')}".strip()),
            ("Triggers", _some(triggers)),
            ("Replicas", f"{replicas[0]} now, {replicas[1]} wanted" if replicas else ""),
            ("Range", f"{low} to {high}"),
            (
                "Last active",
                when(status.get("lastActiveTime"), context.get("now") or datetime.now(UTC)),
            ),
        ),
        conditions=explain(conditions, _SCALED_OBJECT),
        related=[
            *(
                _link("Target", "apps", "v1", apps[target_kind], namespace, target.get("name"))
                if target_kind in apps and target.get("apiVersion", "apps/v1") == "apps/v1"
                else []
            ),
            *(
                _link(
                    "Autoscaler",
                    "autoscaling",
                    "v2",
                    "horizontalpodautoscalers",
                    namespace,
                    autoscaler,
                )
                if ready
                else []
            ),
        ],
    )


# --- Karpenter ---

_NODE_POOL: dict[str, Meaning] = {
    "Ready": (
        "True",
        "Karpenter can launch nodes from this pool",
        "Karpenter cannot launch nodes from this pool",
    ),
    "NodeClassReady": (
        "True",
        "The node class the pool uses is ready",
        "The node class the pool uses is not ready, so no node can be launched",
    ),
    "ValidationSucceeded": (
        "True",
        "The pool's settings are valid",
        "The pool's settings are not valid",
    ),
}
_NODE_CLAIM: dict[str, Meaning] = {
    "Launched": (
        "True",
        "The cloud provider created the machine",
        "The machine is not created yet",
    ),
    "Registered": (
        "True",
        "The machine joined the cluster as a node",
        "The machine has not joined the cluster yet",
    ),
    "Initialized": (
        "True",
        "The node is ready for pods",
        "The node is not ready for pods yet",
    ),
    "Ready": ("True", "The node is launched, joined and ready", "The node is not ready yet"),
    "Drifted": (
        "False",
        "The node matches its pool",
        "The node no longer matches its pool and will be replaced",
    ),
    "Consolidatable": ("True", "Karpenter may replace this node with a cheaper one", ""),
    "Empty": ("False", "", ""),
}


def node_pool(obj: dict[str, Any], context: Context) -> Curated:
    spec, status = _dict(obj.get("spec")), _dict(obj.get("status"))
    conditions = status.get("conditions")
    ready = _is(conditions, "Ready")
    template = _dict(_dict(spec.get("template")).get("spec"))
    node_class = _dict(template.get("nodeClassRef"))
    limits = _dict(spec.get("limits"))
    used = _dict(status.get("resources"))
    disruption = _dict(spec.get("disruption"))
    why = _why(conditions, "Ready") if ready is False else ""
    summary = (
        "Karpenter cannot launch nodes from this pool." + (f" Karpenter says: {why}" if why else "")
        if ready is False
        else "Karpenter can launch nodes from this pool."
    )
    return Curated(
        # Older Karpenter versions report no conditions on a pool: that is not a failure.
        status="Not ready" if ready is False else "Ready",
        tone="bad" if ready is False else "ok",
        summary=summary,
        facts=_facts(
            ("Nodes", used.get("nodes")),
            ("In use", ", ".join(f"{k} {used[k]}" for k in ("cpu", "memory") if used.get(k))),
            ("Limits", ", ".join(f"{k} {v}" for k, v in list(limits.items())[:4]) or "None"),
            ("Node class", f"{node_class.get('kind', '')} {node_class.get('name', '')}".strip()),
            ("Consolidation", disruption.get("consolidationPolicy")),
            ("Consolidate after", disruption.get("consolidateAfter")),
            ("Weight", spec.get("weight")),
        ),
        conditions=explain(conditions, _NODE_POOL),
    )


def node_claim(obj: dict[str, Any], context: Context) -> Curated:
    status = _dict(obj.get("status"))
    meta = _dict(obj.get("metadata"))
    labels = _dict(meta.get("labels"))
    conditions = status.get("conditions")
    steps = [
        ("Launched", "Launching"),
        ("Registered", "Registering"),
        ("Initialized", "Initializing"),
    ]
    waiting = next((name for kind, name in steps if not _is(conditions, kind)), None)
    failed = next((kind for kind, _ in steps if _is(conditions, kind) is False), None)
    pool = labels.get("karpenter.sh/nodepool")
    if meta.get("deletionTimestamp"):
        name, tone, summary = "Terminating", "warning", "The node is being drained and removed."
    elif waiting is None:
        name, tone, summary = (
            "Ready",
            "ok",
            "The machine is launched, joined the cluster and takes pods.",
        )
        if _is(conditions, "Drifted"):
            name, tone = "Drifted", "warning"
            summary = "The node no longer matches its pool and will be replaced."
    else:
        name, tone = waiting, "warning"
        summary = {
            "Launching": "The cloud provider has not created the machine yet.",
            "Registering": "The machine is created but has not joined the cluster yet.",
            "Initializing": "The node joined the cluster but is not ready for pods yet.",
        }[waiting]
        if failed and (why := _why(conditions, failed)):
            summary += f" Karpenter says: {why}"
    return Curated(
        status=name,
        tone=tone,
        summary=summary,
        facts=_facts(
            ("Node", status.get("nodeName")),
            ("Node pool", pool),
            ("Instance type", labels.get("node.kubernetes.io/instance-type")),
            ("Zone", labels.get("topology.kubernetes.io/zone")),
            ("Capacity", labels.get("karpenter.sh/capacity-type")),
            ("Machine", status.get("providerID")),
        ),
        conditions=explain(conditions, _NODE_CLAIM),
        related=[
            *_link("Node", "", "v1", "nodes", None, status.get("nodeName")),
            *_link("Node pool", "karpenter.sh", _version(obj), "nodepools", None, pool),
        ],
    )


# --- Gateway API ---

_GATEWAY: dict[str, Meaning] = {
    "Accepted": (
        "True",
        "The controller accepted this gateway",
        "The controller did not accept this gateway, so it serves no traffic",
    ),
    "Programmed": (
        "True",
        "The gateway is set up in the data plane and can take traffic",
        "The gateway is not set up in the data plane yet, so it takes no traffic",
    ),
    "ResolvedRefs": (
        "True",
        "Every certificate and route kind the listener names was found",
        "A certificate or a route kind the listener names was not found",
    ),
    "Conflicted": (
        "False",
        "The listener does not clash with another one",
        "The listener clashes with another one on the same port or hostname",
    ),
}
_ROUTE: dict[str, Meaning] = {
    "Accepted": (
        "True",
        "The gateway accepted this route",
        "The gateway did not accept this route, so it serves no traffic through it",
    ),
    "ResolvedRefs": (
        "True",
        "Every backend the route names was found",
        "A backend the route names was not found or may not be used",
    ),
}
_GATEWAY_GROUP = "gateway.networking.k8s.io"
_LISTENER = ("name", "protocol", "port")


def gateway(obj: dict[str, Any], context: Context) -> Curated:
    spec, status = _dict(obj.get("spec")), _dict(obj.get("status"))
    conditions = status.get("conditions")
    accepted, programmed = _is(conditions, "Accepted"), _is(conditions, "Programmed")
    listeners = [_dict(item) for item in _list(spec.get("listeners"))]
    reported = [_dict(item) for item in _list(status.get("listeners"))]
    routes = sum(int(item.get("attachedRoutes") or 0) for item in reported)
    addresses = [str(_dict(a).get("value", "")) for a in _list(status.get("addresses"))]

    if accepted is False:
        name, tone, kind = "Not accepted", "bad", "Accepted"
    elif programmed is False:
        name, tone, kind = "Not programmed", "bad", "Programmed"
    elif programmed:
        name, tone, kind = "Programmed", "ok", ""
    else:
        name, tone, kind = "Waiting", "warning", ""
    attached = f"{routes} route{'' if routes == 1 else 's'}"
    summary = {
        "Not accepted": "The controller did not accept this gateway, so it serves no traffic.",
        "Not programmed": "The gateway is accepted but not set up yet, so it takes no traffic.",
        "Programmed": f"The gateway takes traffic. {attached} attached.",
        "Waiting": "No controller has reported on this gateway yet. Check that its class exists.",
    }[name]
    if kind and (why := _why(conditions, kind)):
        summary += f" The controller says: {why}"

    explained = explain(conditions, _GATEWAY)
    for item in reported[:6]:
        explained += [
            c
            for c in explain(item.get("conditions"), _GATEWAY, f"Listener {item.get('name', '')}: ")
            if c.state != "ok"
        ]
    return Curated(
        status=name,
        tone=tone,
        summary=summary,
        facts=_facts(
            ("Class", spec.get("gatewayClassName")),
            ("Addresses", _some([a for a in addresses if a])),
            (
                "Listeners",
                _some(
                    [
                        " ".join(str(item.get(k, "")) for k in _LISTENER).strip()
                        for item in listeners
                    ]
                ),
            ),
            ("Routes", routes if reported else ""),
        ),
        conditions=explained,
        related=_link(
            "Class",
            _GATEWAY_GROUP,
            _version(obj),
            "gatewayclasses",
            None,
            spec.get("gatewayClassName"),
        ),
    )


def http_route(obj: dict[str, Any], context: Context) -> Curated:
    spec, status = _dict(obj.get("spec")), _dict(obj.get("status"))
    namespace = _namespace(obj)
    wanted = [_dict(p) for p in _list(spec.get("parentRefs"))]
    parents = [_dict(p) for p in _list(status.get("parents"))]
    backends: list[dict[str, Any]] = []
    for rule in _list(spec.get("rules")):
        backends += [_dict(b) for b in _list(_dict(rule).get("backendRefs"))]

    refused = [p for p in parents if _is(p.get("conditions"), "Accepted") is False]
    unresolved = [p for p in parents if _is(p.get("conditions"), "ResolvedRefs") is False]
    if not parents:
        name, tone = "Not attached", "warning"
        summary = "No gateway has reported on this route. Check that the gateway it names exists."
    elif refused:
        name, tone = "Not accepted", "bad"
        summary = "A gateway did not accept this route, so it serves no traffic through it."
        if why := _why(refused[0].get("conditions"), "Accepted"):
            summary += f" The gateway says: {why}"
    elif unresolved:
        name, tone = "Backend not found", "bad"
        summary = "A backend the route names was not found or may not be used."
        if why := _why(unresolved[0].get("conditions"), "ResolvedRefs"):
            summary += f" The gateway says: {why}"
    else:
        name, tone = "Accepted", "ok"
        summary = "Every gateway accepted this route, and every backend was found."

    explained: list[Explained] = []
    for parent in parents[:6]:
        ref = _dict(parent.get("parentRef"))
        prefix = f"{ref.get('name', '')}: " if len(parents) > 1 else ""
        explained += explain(parent.get("conditions"), _ROUTE, prefix)

    related: list[Related] = []
    for ref in wanted[:4]:
        if (
            ref.get("kind", "Gateway") == "Gateway"
            and ref.get("group", _GATEWAY_GROUP) == _GATEWAY_GROUP
        ):
            related += _link(
                "Gateway",
                _GATEWAY_GROUP,
                _version(obj),
                "gateways",
                ref.get("namespace") or namespace,
                ref.get("name"),
            )
    seen: set[tuple[str | None, str]] = set()
    names = []
    for backend in backends:
        port = f":{backend['port']}" if backend.get("port") else ""
        weight = f" ({backend['weight']})" if len(backends) > 1 and "weight" in backend else ""
        names.append(f"{backend.get('name', '')}{port}{weight}")
        where = backend.get("namespace") or namespace
        key = (where, str(backend.get("name", "")))
        if (
            backend.get("kind", "Service") == "Service"
            and not backend.get("group")
            and key not in seen
        ):
            seen.add(key)
            if len(seen) <= MAX_LIST:
                related += _link("Backend", "", "v1", "services", where, backend.get("name"))
    return Curated(
        status=name,
        tone=tone,
        summary=summary,
        facts=_facts(
            ("Hostnames", _some([str(h) for h in _list(spec.get("hostnames"))]) or "Any"),
            ("Gateways", _some([str(p.get("name", "")) for p in wanted])),
            ("Backends", _some(list(dict.fromkeys(names)))),
            ("Rules", len(_list(spec.get("rules"))) or ""),
        ),
        conditions=explained,
        related=related,
    )


# --- Argo Rollouts ---

_ROLLOUT: dict[str, Meaning] = {
    "Available": (
        "True",
        "Enough pods are ready to serve",
        "Too few pods are ready to serve",
    ),
    "Progressing": (
        "True",
        "The rollout is moving, or finished moving, to the new version",
        "The rollout stopped moving to the new version before it finished",
    ),
    "Healthy": ("True", "The new version is fully rolled out", ""),
    "Completed": ("True", "The new version is fully rolled out", ""),
    "Paused": ("False", "The rollout is not paused", "The rollout waits to be promoted"),
    "InvalidSpec": (
        "False",
        "The rollout's settings are valid",
        "The rollout's settings are not valid",
    ),
    "ReplicaFailure": ("False", "Pods can be created", "Pods cannot be created"),
}


def rollout(obj: dict[str, Any], context: Context) -> Curated:
    spec, status = _dict(obj.get("spec")), _dict(obj.get("status"))
    strategy = _dict(spec.get("strategy"))
    canary, blue_green = _dict(strategy.get("canary")), _dict(strategy.get("blueGreen"))
    kind = "Canary" if "canary" in strategy else "Blue-green" if "blueGreen" in strategy else ""
    steps = _list(canary.get("steps"))
    index = status.get("currentStepIndex")
    phase = str(status.get("phase") or "")
    conditions = status.get("conditions")

    weight: Any = None
    if kind == "Canary":
        reported = _dict(_dict(_dict(status.get("canary")).get("weights")).get("canary")).get(
            "weight"
        )
        if reported is not None:
            weight = reported
        elif isinstance(index, int) and steps:
            # Without a traffic router the weight is the last one a finished step set.
            done = [_dict(s).get("setWeight") for s in steps[:index]]
            weight = (
                100
                if index >= len(steps)
                else next((w for w in reversed(done) if w is not None), 0)
            )
    tones = {"Healthy": "ok", "Progressing": "warning", "Paused": "warning", "Degraded": "bad"}
    name = phase or "Unknown"
    if spec.get("paused") and phase != "Degraded":
        name = "Paused"
    step = (
        f"{min(index + 1, len(steps))} of {len(steps)}" if isinstance(index, int) and steps else ""
    )
    summary = {
        "Healthy": "The new version is fully rolled out.",
        "Progressing": "The rollout is moving to the new version.",
        "Paused": "The rollout is paused and waits to be promoted."
        + (f" The new version takes {weight}% of traffic." if weight not in (None, 100) else ""),
        "Degraded": "The rollout failed: the new version did not become healthy.",
    }.get(name, "Argo Rollouts has not reported on this rollout yet.")
    if name in ("Degraded", "Progressing", "Paused") and (said := _text(status.get("message"))):
        summary += f" Argo Rollouts says: {said}"

    namespace = _namespace(obj)
    workload = _dict(spec.get("workloadRef"))
    services = [
        ("Stable service", canary.get("stableService")),
        ("Canary service", canary.get("canaryService")),
        ("Active service", blue_green.get("activeService")),
        ("Preview service", blue_green.get("previewService")),
    ]
    related: list[Related] = []
    for label, service in services:
        related += _link(label, "", "v1", "services", namespace, service)
    if workload.get("kind") == "Deployment":
        related += _link(
            "Template from", "apps", "v1", "deployments", namespace, workload.get("name")
        )
    wanted = spec.get("replicas", 1)
    return Curated(
        status=name,
        tone=tones.get(name, "warning"),
        summary=summary,
        facts=_facts(
            ("Strategy", kind),
            ("Step", step),
            ("Weight", f"{weight}%" if weight is not None else ""),
            ("Ready", f"{status.get('readyReplicas') or 0} of {wanted}"),
            ("Updated", status.get("updatedReplicas")),
            ("Aborted", "Yes" if status.get("abort") else ""),
        ),
        conditions=explain(conditions, _ROLLOUT),
        related=related,
    )


VIEWS: dict[tuple[str, str], View] = {
    ("cert-manager.io", "certificates"): View(
        ("Expires", "Renews", "Issuer", "Secret"), certificate
    ),
    ("cert-manager.io", "issuers"): View(("Type", "Server"), issuer),
    ("cert-manager.io", "clusterissuers"): View(("Type", "Server"), issuer),
    ("keda.sh", "scaledobjects"): View(
        ("Target", "Triggers", "Replicas", "Range"), scaled_object, keda_context
    ),
    ("karpenter.sh", "nodepools"): View(("Nodes", "In use", "Limits", "Node class"), node_pool),
    ("karpenter.sh", "nodeclaims"): View(
        ("Node", "Node pool", "Instance type", "Zone", "Capacity"), node_claim
    ),
    (_GATEWAY_GROUP, "gateways"): View(("Class", "Addresses", "Listeners", "Routes"), gateway),
    (_GATEWAY_GROUP, "httproutes"): View(("Hostnames", "Gateways", "Backends"), http_route),
    ("argoproj.io", "rollouts"): View(("Strategy", "Step", "Weight", "Ready"), rollout),
}


def read(
    api: ApiClient | None,
    group: str,
    resource: str,
    namespace: str | None,
    objects: list[dict[str, Any]],
) -> list[Curated | None]:
    """One reading per object; None for an object that cannot be read (never an error)."""
    view = VIEWS[(group, resource)]
    context: Context = {"now": datetime.now(UTC)}
    if view.context and api is not None and objects:
        context.update(view.context(api, namespace))
    out: list[Curated | None] = []
    for obj in objects:
        try:
            out.append(view.read(obj, context))
        except Exception:  # an object of a shape nobody expected still shows, as plain YAML
            out.append(None)
    return out


def cells(view: View, reading: Curated | None) -> list[str]:
    """The list's cells for the view's columns, after Name: Status first."""
    if reading is None:
        return ["", *("" for _ in view.columns)]
    facts = {fact.label: fact.value for fact in reading.facts}
    return [reading.status, *(facts.get(column, "") for column in view.columns)]
