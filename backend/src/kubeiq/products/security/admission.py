"""Policy Management (ADR 0074): the admission policies a cluster has, what breaks them, the
exceptions and when they end, and policies KubeiQ drafts.

Reads Kyverno, OPA Gatekeeper and Kubernetes' own ValidatingAdmissionPolicy. KubeiQ installs none
of them and applies nothing: a draft is text to review and put in Git.
"""

import re
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

import yaml
from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from pydantic import BaseModel, Field

from kubeiq.clusters.kube import resource_path
from kubeiq.core.k8s import get_json
from kubeiq.investigations.models import UtcDatetime
from kubeiq.products.security import gatekeeper
from kubeiq.products.security.models import Target
from kubeiq.security.redaction import redact

KYVERNO, KYVERNO_CEL = "kyverno.io", "policies.kyverno.io"
REPORTS = ("wgpolicyk8s.io", "openreports.io")
NATIVE = "admissionregistration.k8s.io"
TTL_LABEL = "cleanup.kyverno.io/ttl"  # Kyverno removes the object when it passes
EXPIRES = "kubeiq.io/expires"  # a date, for engines that remove nothing
MAX_OBJECTS = 500
MAX_VIOLATIONS = 2000
SOON = timedelta(days=14)
MAX_DAYS = 90
# Never matched by a draft: a policy that refuses these can lock a cluster.
SYSTEM_NAMESPACES = [
    "kube-system",
    "kube-public",
    "kube-node-lease",
    "kyverno",
    "gatekeeper-system",
]

Engine = Literal["kyverno", "gatekeeper", "kubernetes"]
Action = Literal["enforce", "audit", "warn", "off"]
ExpiryState = Literal["expired", "soon", "ok", "none"]


class PolicyError(ValueError):
    """Shown to the user as it is."""


class Policy(BaseModel):
    engine: Engine
    kind: str
    name: str
    namespace: str | None = None
    title: str = ""
    category: str = ""
    description: str = ""
    action: Action = "audit"
    violations: int | None = None  # None: this engine does not report them
    ready: bool | None = None
    legacy: bool = False  # a Kyverno ClusterPolicy: the kind Kyverno is replacing


class Violation(BaseModel):
    engine: Engine
    policy: str
    rule: str = ""
    message: str = ""
    target: Target


class PolicyException(BaseModel):
    engine: Engine
    name: str
    namespace: str | None = None
    policies: list[str] = []
    expires_at: UtcDatetime | None = None
    state: ExpiryState = "none"
    removed_by_engine: bool = False  # Kyverno deletes it at that time
    created_at: UtcDatetime | None = None


class Engines(BaseModel):
    kyverno: bool = False
    kyverno_cel: str | None = None  # the API version its CEL policies are served at
    gatekeeper: bool = False
    kubernetes: bool = False  # ValidatingAdmissionPolicy


class PolicyState(BaseModel):
    engines: Engines = Field(default_factory=Engines)
    policies: list[Policy] = []
    violations: list[Violation] = []
    exceptions: list[PolicyException] = []
    notes: list[str] = []


# --- reading -------------------------------------------------------------------------------------


def _meta(obj: dict[str, Any]) -> dict[str, Any]:
    return obj.get("metadata") or {}


def _time(text: Any) -> datetime | None:
    try:
        found = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


_DURATION = re.compile(r"(\d+)([smhd])")
_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def expiry(obj: dict[str, Any], now: datetime) -> tuple[datetime | None, ExpiryState, bool]:
    """When an exception ends, how close that is, and whether the engine itself removes it.
    Kyverno's TTL label is a time, a date, or a duration counted from when it was made."""
    meta = _meta(obj)
    ttl = str((meta.get("labels") or {}).get(TTL_LABEL) or "")
    ends: datetime | None = None
    by_engine = False
    if ttl:
        if parts := _DURATION.fullmatch(ttl):
            created = _time(meta.get("creationTimestamp"))
            if created:
                ends = created + timedelta(seconds=int(parts[1]) * _UNITS[parts[2]])
        else:
            # A label cannot hold ":", so Kyverno writes times as 2027-03-01T000000Z.
            compact = re.fullmatch(r"(\d{4}-\d{2}-\d{2})T(\d{2})(\d{2})(\d{2})Z", ttl)
            ends = _time(
                f"{compact[1]}T{compact[2]}:{compact[3]}:{compact[4]}Z" if compact else ttl
            )
        by_engine = ends is not None
    if ends is None:
        ends = _time((meta.get("annotations") or {}).get(EXPIRES))
    if ends is None:
        return None, "none", False
    if ends <= now:
        return ends, "expired", by_engine
    return ends, ("soon" if ends - now <= SOON else "ok"), by_engine


class _Reader:
    """Lists with the notes that explain what is missing."""

    def __init__(self, api: ApiClient) -> None:
        self.api = api
        self.refused: set[str] = set()
        self.groups: dict[str, str] = {}

    def discover(self) -> None:
        for group in get_json(self.api, "/apis").get("groups") or []:
            version = (group.get("preferredVersion") or {}).get("version")
            if group.get("name") and version:
                self.groups[str(group["name"])] = str(version)

    def resources(self, group: str) -> list[str]:
        if group not in self.groups:
            return []
        try:
            found = get_json(self.api, f"/apis/{group}/{self.groups[group]}").get("resources")
        except ApiException:
            return []
        return [
            str(r["name"])
            for r in found or []
            if "/" not in r.get("name", "") and "list" in (r.get("verbs") or [])
        ]

    def list(self, group: str, resource: str, version: str | None = None) -> list[dict[str, Any]]:
        version = version or self.groups.get(group)
        if version is None:
            return []
        try:
            path = resource_path(group, version, resource)
            return get_json(self.api, path, [("limit", str(MAX_OBJECTS))]).get("items") or []
        except ApiException as exc:
            if exc.status in (401, 403):
                self.refused.add(group)
            return []


def _kyverno_action(spec: dict[str, Any]) -> Action:
    """Enforce when any rule refuses: a ClusterPolicy says it once or per rule."""
    values = [str(spec.get("validationFailureAction") or "")]
    for rule in spec.get("rules") or []:
        validate = rule.get("validate") or {}
        values.append(
            str(validate.get("failureAction") or validate.get("validationFailureAction") or "")
        )
    return "enforce" if any(v.lower() == "enforce" for v in values) else "audit"


def _cel_action(actions: Any) -> Action:
    found = {str(a).lower() for a in actions or []}
    if "deny" in found:
        return "enforce"
    if "warn" in found:
        return "warn"
    return "audit" if "audit" in found else "off"


def _ready(obj: dict[str, Any]) -> bool | None:
    status = obj.get("status") or {}
    conditions = status.get("conditions") or (status.get("conditionStatus") or {}).get("conditions")
    for condition in conditions or []:
        if condition.get("type") == "Ready":
            return bool(condition.get("status") == "True")
    return None


def _described(obj: dict[str, Any], engine: Engine, kind: str, **more: Any) -> Policy:
    meta = _meta(obj)
    notes = meta.get("annotations") or {}
    return Policy(
        engine=engine,
        kind=kind,
        name=str(meta.get("name") or ""),
        namespace=meta.get("namespace"),
        title=str(notes.get("policies.kyverno.io/title") or "")[:200],
        category=str(notes.get("policies.kyverno.io/category") or "")[:80],
        description=str(notes.get("policies.kyverno.io/description") or "").strip()[:600],
        **more,
    )


def _kind(resource: str) -> str:
    """validatingpolicies -> ValidatingPolicy, as far as a list's items leave it out."""
    known = {
        "clusterpolicies": "ClusterPolicy",
        "policies": "Policy",
        "validatingpolicies": "ValidatingPolicy",
        "namespacedvalidatingpolicies": "NamespacedValidatingPolicy",
        "imagevalidatingpolicies": "ImageValidatingPolicy",
        "namespacedimagevalidatingpolicies": "NamespacedImageValidatingPolicy",
        "mutatingpolicies": "MutatingPolicy",
        "generatingpolicies": "GeneratingPolicy",
        "deletingpolicies": "DeletingPolicy",
    }
    return known.get(resource, resource)


def _reports(reader: _Reader) -> list[tuple[str, str, str, Target]]:
    """Every failed result of the cluster's policy reports: policy, rule, message, object."""
    failed: list[tuple[str, str, str, Target]] = []
    for group in REPORTS:
        for resource in reader.resources(group):
            for report in reader.list(group, resource):
                scope = report.get("scope") or {}
                for result in report.get("results") or []:
                    if result.get("result") != "fail":
                        continue
                    objects = result.get("resources") or ([scope] if scope else [])
                    for obj in objects[:20]:
                        if len(failed) >= MAX_VIOLATIONS:
                            return failed
                        failed.append(
                            (
                                str(result.get("policy") or ""),
                                str(result.get("rule") or ""),
                                redact(str(result.get("message") or ""))[:400],
                                Target(
                                    kind=str(obj.get("kind") or ""),
                                    name=str(obj.get("name") or ""),
                                    namespace=obj.get("namespace")
                                    or _meta(report).get("namespace"),
                                ),
                            )
                        )
    return failed


def read(api: ApiClient, now: datetime | None = None) -> PolicyState:
    """Everything the cluster's policy engines say, in one bounded read."""
    now = now or datetime.now(UTC)
    state = PolicyState()
    reader = _Reader(api)
    try:
        reader.discover()
    except ApiException:
        state.notes.append("KubeiQ could not see which policy engines the cluster has")
        return state

    # Kyverno: the kinds it is replacing, and its CEL kinds.
    legacy = [r for r in reader.resources(KYVERNO) if r in ("clusterpolicies", "policies")]
    modern = [r for r in reader.resources(KYVERNO_CEL) if r.endswith("policies")]
    state.engines.kyverno = bool(legacy or modern)
    if "validatingpolicies" in modern:
        state.engines.kyverno_cel = reader.groups[KYVERNO_CEL]
    for resource in legacy:
        for obj in reader.list(KYVERNO, resource):
            spec = obj.get("spec") or {}
            state.policies.append(
                _described(
                    obj,
                    "kyverno",
                    _kind(resource),
                    action=_kyverno_action(spec),
                    ready=_ready(obj),
                    legacy=True,
                    violations=0,
                )
            )
    for resource in modern:
        for obj in reader.list(KYVERNO_CEL, resource):
            actions = (obj.get("spec") or {}).get("validationActions")
            state.policies.append(
                _described(
                    obj,
                    "kyverno",
                    _kind(resource),
                    action=_cel_action(actions) if actions else "enforce",
                    ready=_ready(obj),
                    violations=0,
                )
            )
    if state.engines.kyverno:
        by_name = {(p.namespace, p.name): p for p in state.policies}
        for policy, rule, message, target in _reports(reader):
            # A namespaced policy is reported as "namespace/name".
            namespace, _, name = policy.rpartition("/")
            found = by_name.get((namespace or None, name))
            if found is None:
                continue  # a report of another tool
            found.violations = (found.violations or 0) + 1
            state.violations.append(
                Violation(engine="kyverno", policy=name, rule=rule, message=message, target=target)
            )
        for group, resource in ((KYVERNO, "policyexceptions"), (KYVERNO_CEL, "policyexceptions")):
            version = "v2" if group == KYVERNO else None
            for obj in reader.list(group, resource, version):
                spec = obj.get("spec") or {}
                names = [str(e.get("policyName") or "") for e in spec.get("exceptions") or []]
                names += [str(r.get("name") or "") for r in spec.get("policyRefs") or []]
                ends, how, by_engine = expiry(obj, now)
                state.exceptions.append(
                    PolicyException(
                        engine="kyverno",
                        name=str(_meta(obj).get("name") or ""),
                        namespace=_meta(obj).get("namespace"),
                        policies=sorted({n for n in names if n}),
                        expires_at=ends,
                        state=how,
                        removed_by_engine=by_engine,
                        created_at=_time(_meta(obj).get("creationTimestamp")),
                    )
                )

    # Gatekeeper: the reader Cluster Security's scan already uses.
    constraints = gatekeeper.collect(api)
    if constraints is not None:
        result, notes = constraints
        state.engines.gatekeeper = True
        state.notes += notes
        for constraint in result.rules:
            does = constraint.action
            action: Action = "enforce" if does == "deny" else "warn" if does == "warn" else "audit"
            state.policies.append(
                Policy(
                    engine="gatekeeper",
                    kind=constraint.kind,
                    name=constraint.name,
                    action=action,
                    violations=constraint.violations,
                )
            )
        for finding in result.findings[: MAX_VIOLATIONS - len(state.violations)]:
            check = finding.checks[0] if finding.checks else None
            state.violations.append(
                Violation(
                    engine="gatekeeper",
                    policy=check.id.rsplit("/", 1)[-1] if check else "",
                    message=finding.description[:400] or finding.title,
                    target=finding.target,
                )
            )

    # Kubernetes' own: a policy does nothing until a binding says how.
    if "validatingadmissionpolicies" in reader.resources(NATIVE):
        state.engines.kubernetes = True
        bound: dict[str, list[Any]] = {}
        for binding in reader.list(NATIVE, "validatingadmissionpolicybindings"):
            spec = binding.get("spec") or {}
            bound.setdefault(str(spec.get("policyName") or ""), []).extend(
                spec.get("validationActions") or []
            )
        for obj in reader.list(NATIVE, "validatingadmissionpolicies"):
            name = str(_meta(obj).get("name") or "")
            state.policies.append(
                _described(
                    obj,
                    "kubernetes",
                    "ValidatingAdmissionPolicy",
                    action=_cel_action(bound.get(name)),
                )
            )

    if reader.refused:
        state.notes.append(
            "KubeiQ may not read everything about the cluster's policies. Apply KubeiQ's "
            "read-only role again to include them"
        )
    state.policies.sort(key=lambda p: (-(p.violations or 0), p.engine, p.name))
    order: dict[str, int] = {"expired": 0, "none": 1, "soon": 2, "ok": 3}
    state.exceptions.sort(key=lambda e: (order[e.state], e.name))
    return state


def scoped(state: PolicyState, namespaces: set[str] | None) -> PolicyState:
    """What someone with some namespaces sees: their namespaces' violations and exceptions, and
    every policy with the count of what they can see."""
    if namespaces is None:
        return state
    violations = [v for v in state.violations if v.target.namespace in namespaces]
    counts: dict[tuple[str, str], int] = {}
    for v in violations:
        counts[(v.engine, v.policy)] = counts.get((v.engine, v.policy), 0) + 1
    policies = [
        p.model_copy(
            update={
                "violations": None if p.violations is None else counts.get((p.engine, p.name), 0)
            }
        )
        for p in state.policies
        if p.namespace is None or p.namespace in namespaces
    ]
    return PolicyState(
        engines=state.engines,
        policies=policies,
        violations=violations,
        exceptions=[e for e in state.exceptions if e.namespace in namespaces],
        notes=state.notes,
    )


# --- drafts --------------------------------------------------------------------------------------

_CONTAINERS = (
    "object.spec.containers + (has(object.spec.initContainers) ? object.spec.initContainers : [])"
)
_CHANGED = "request.operation != 'UPDATE' || object.spec != oldObject.spec"
_DEBUG = "has(object.spec.ephemeralContainers) ? object.spec.ephemeralContainers : []"
_PREFIX = re.compile(r"[a-z0-9][a-z0-9._:/-]{0,199}")
_LABEL = re.compile(r"[a-zA-Z0-9]([a-zA-Z0-9._/-]{0,61}[a-zA-Z0-9])?")
_NAME = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")


class Template(BaseModel):
    id: str
    title: str
    why: str
    message: str
    expression: str  # CEL; "{values}" is a list of quoted strings from the user
    values: str | None = None  # what the list holds, when it needs one
    example: str | None = None
    variables: dict[str, str] = {}
    # Whether a debug (ephemeral) container must keep the rule too. Not where one cannot: it has
    # no resources to set, and a debugger needs to write.
    ephemeral: bool = True
    pack: str = "baseline"  # "ai": for agents, MCP servers and model servers


TEMPLATES: list[Template] = [
    Template(
        id="no-privileged",
        title="No privileged containers",
        why="A privileged container has the node's full access. Almost nothing needs it.",
        message="Privileged containers are not allowed",
        expression=(
            "variables.containers.all(c, !has(c.securityContext) || "
            "!has(c.securityContext.privileged) || c.securityContext.privileged == false)"
        ),
        variables={"containers": _CONTAINERS},
    ),
    Template(
        id="run-as-non-root",
        title="Containers run as a non-root user",
        why="A process that is root in its container is one mistake away from root on the node.",
        message="Set runAsNonRoot: true on the pod or on every container",
        expression=(
            "variables.containers.all(c, (has(c.securityContext) && "
            "has(c.securityContext.runAsNonRoot)) ? c.securityContext.runAsNonRoot == true : "
            "variables.podNonRoot)"
        ),
        variables={
            "containers": _CONTAINERS,
            "podNonRoot": (
                "has(object.spec.securityContext) && "
                "has(object.spec.securityContext.runAsNonRoot) && "
                "object.spec.securityContext.runAsNonRoot == true"
            ),
        },
    ),
    Template(
        id="no-host-namespaces",
        title="No host network, PID or IPC",
        why="Sharing the node's namespaces lets a pod see and reach what other pods do.",
        message="hostNetwork, hostPID and hostIPC are not allowed",
        expression=(
            "(!has(object.spec.hostNetwork) || object.spec.hostNetwork == false) && "
            "(!has(object.spec.hostPID) || object.spec.hostPID == false) && "
            "(!has(object.spec.hostIPC) || object.spec.hostIPC == false)"
        ),
    ),
    Template(
        id="memory-limits",
        title="Every container has a memory limit",
        why="Without one, a leak in one container takes the node's memory from all the others.",
        message="Every container needs resources.limits.memory",
        expression=(
            "variables.containers.all(c, has(c.resources) && has(c.resources.limits) && "
            "'memory' in c.resources.limits)"
        ),
        variables={"containers": _CONTAINERS},
        ephemeral=False,
    ),
    Template(
        id="no-latest-tag",
        title="Images name a version",
        why="An image without a tag, or tagged latest, changes without anyone deploying.",
        message="Name a version or a digest for every image, not latest",
        expression=(
            "variables.containers.all(c, c.image.contains('@sha256:') || "
            "(c.image.lastIndexOf(':') > c.image.lastIndexOf('/') && "
            "!c.image.endsWith(':latest')))"
        ),
        variables={"containers": _CONTAINERS},
    ),
    Template(
        id="images-by-digest",
        title="Images are named by digest",
        why="A digest is the only image name that cannot be made to mean other bytes.",
        message="Name every image by digest (name@sha256:...)",
        expression="variables.containers.all(c, c.image.contains('@sha256:'))",
        variables={"containers": _CONTAINERS},
    ),
    Template(
        id="allowed-registries",
        title="Images come from your registries",
        why="An image from anywhere is code from anyone.",
        message="Images must come from an allowed registry",
        expression="variables.containers.all(c, {values}.exists(p, c.image.startsWith(p)))",
        values="registries",
        example="ghcr.io/your-org/",
        variables={"containers": _CONTAINERS},
    ),
    Template(
        id="required-labels",
        title="Pods carry your labels",
        why="Labels such as team or app say who owns a pod when it breaks at night.",
        message="A required label is missing",
        expression="has(object.metadata.labels) && {values}.all(l, l in object.metadata.labels)",
        values="labels",
        example="team",
    ),
    # The AI pack: what an agent, MCP server or model server should not be given. Meant for
    # the pods that carry a label (DraftIn.labels), not for every pod in the cluster.
    Template(
        id="ai-no-api-token",
        title="No Kubernetes token unless asked for",
        why="An agent that never calls the Kubernetes API should not carry a token for it.",
        message="Set automountServiceAccountToken: false",
        expression=(
            "has(object.spec.automountServiceAccountToken) && "
            "object.spec.automountServiceAccountToken == false"
        ),
        pack="ai",
    ),
    Template(
        id="ai-no-secret-env",
        title="No Secrets in the environment",
        why="An agent that can be made to print its environment gives away what is in it.",
        message="Mount Secrets as files instead of environment variables",
        expression=(
            "variables.containers.all(c, (!has(c.env) || c.env.all(e, !has(e.valueFrom) || "
            "!has(e.valueFrom.secretKeyRef))) && (!has(c.envFrom) || "
            "c.envFrom.all(f, !has(f.secretRef))))"
        ),
        variables={"containers": _CONTAINERS},
        pack="ai",
    ),
    Template(
        id="ai-read-only-root",
        title="Read-only root filesystem",
        why="Code a model is talked into writing should have nowhere to stay.",
        message="Set readOnlyRootFilesystem: true on every container",
        expression=(
            "variables.containers.all(c, has(c.securityContext) && "
            "has(c.securityContext.readOnlyRootFilesystem) && "
            "c.securityContext.readOnlyRootFilesystem == true)"
        ),
        variables={"containers": _CONTAINERS},
        ephemeral=False,
        pack="ai",
    ),
]


class DraftIn(BaseModel):
    template: str
    engine: Literal["kyverno", "kubernetes"]
    enforce: bool = False  # a new policy starts by reporting
    values: list[str] = Field(default_factory=list, max_length=30)
    # Only pods with these labels. Empty: every pod outside the system namespaces.
    labels: dict[str, str] = Field(default_factory=dict, max_length=5)


class Draft(BaseModel):
    filename: str
    yaml: str
    notes: list[str] = []


def _quoted(template: Template, values: list[str]) -> str:
    pattern = _LABEL if template.values == "labels" else _PREFIX
    cleaned = [v.strip() for v in values if v.strip()]
    if not cleaned:
        raise PolicyError(f"Name at least one of the {template.values}")
    for value in cleaned:
        # They go into an expression inside quotes: nothing that could end the quote.
        if not pattern.fullmatch(value):
            raise PolicyError(f"{value[:60]!r} cannot be used here")
    if template.values == "registries":
        # Compared as the start of an image name, so it must end where a name part ends:
        # "ghcr.io/acme" would also allow "ghcr.io/acme-evil/...".
        cleaned = [v if v.endswith("/") else f"{v}/" for v in cleaned]
    return "[" + ", ".join(f"'{v}'" for v in cleaned) + "]"


def _dump(*documents: dict[str, Any]) -> str:
    return "---\n".join(
        yaml.safe_dump(d, sort_keys=False, default_flow_style=False, width=100) for d in documents
    )


def draft(body: DraftIn, engines: Engines) -> Draft:
    """One policy as YAML, from a fixed template. For Kyverno only its CEL kind
    (ValidatingPolicy): the older ClusterPolicy is on its way out."""
    template = next((t for t in TEMPLATES if t.id == body.template), None)
    if template is None:
        raise PolicyError("No such policy")
    expression = template.expression
    if template.values:
        expression = expression.replace("{values}", _quoted(template, body.values))
    name = f"kubeiq-{template.id}"
    rules = {
        "resourceRules": [
            {
                "apiGroups": [""],
                "apiVersions": ["v1"],
                "operations": ["CREATE", "UPDATE"],
                # A debug container is added through its own subresource.
                "resources": ["pods", "pods/ephemeralcontainers"],
            }
        ]
    }
    not_system: dict[str, Any] = {
        "namespaceSelector": {
            "matchExpressions": [
                {
                    "key": "kubernetes.io/metadata.name",
                    "operator": "NotIn",
                    "values": SYSTEM_NAMESPACES,
                }
            ]
        }
    }
    for key, value in body.labels.items():
        if not _LABEL.fullmatch(key) or not _LABEL.fullmatch(value):
            raise PolicyError(f"{key[:60]}={value[:60]} is not a label")
    if body.labels:
        not_system = {**not_system, "objectSelector": {"matchLabels": dict(body.labels)}}
        notes_scope = "Only pods with " + ", ".join(f"{k}={v}" for k, v in body.labels.items())
    else:
        notes_scope = ""
    # A pod that already runs and breaks the policy must still be able to lose a finalizer or
    # get a label: only a new pod, or a change to a pod's spec, is looked at.
    body_spec: dict[str, Any] = {
        "matchConditions": [{"name": "new-or-changed", "expression": _CHANGED}]
    }
    if template.variables:
        body_spec["variables"] = [
            {"name": key, "expression": value} for key, value in template.variables.items()
        ]
    body_spec["validations"] = [{"expression": expression, "message": template.message}]
    if template.ephemeral and "containers" in template.variables:
        body_spec["variables"].append({"name": "debug", "expression": _DEBUG})
        body_spec["validations"].append(
            {
                "expression": expression.replace("variables.containers", "variables.debug"),
                "message": f"{template.message} (debug containers too)",
            }
        )
    notes = [
        "It reports and refuses nothing. Read what it reports for a week, then turn on enforcing"
        if not body.enforce
        else "It refuses new pods that break it, and a change to the spec of a pod that breaks "
        "it (its image, a debug container). Pods that already run keep running, and their labels "
        "and finalizers can still change",
        "System namespaces are left out, so the cluster's own parts keep starting",
    ]
    if notes_scope:
        notes.append(notes_scope)
    labels = {"app.kubernetes.io/managed-by": "kubeiq-draft"}
    notes_meta = {
        "policies.kyverno.io/title": template.title,
        "policies.kyverno.io/description": template.why,
    }
    if body.engine == "kyverno":
        version = engines.kyverno_cel or "v1alpha1"
        if engines.kyverno_cel is None:
            notes.append(
                "This cluster does not serve Kyverno's ValidatingPolicy. Check the apiVersion "
                "against the Kyverno version you install"
            )
        policy = {
            "apiVersion": f"{KYVERNO_CEL}/{version}",
            "kind": "ValidatingPolicy",
            "metadata": {"name": name, "labels": labels, "annotations": notes_meta},
            "spec": {
                "validationActions": ["Deny"] if body.enforce else ["Audit"],
                "matchConstraints": {**rules, **not_system},
                **body_spec,
            },
        }
        return Draft(filename=f"{name}.yaml", yaml=_dump(policy), notes=notes)
    policy = {
        "apiVersion": f"{NATIVE}/v1",
        "kind": "ValidatingAdmissionPolicy",
        "metadata": {"name": name, "labels": labels, "annotations": notes_meta},
        "spec": {"failurePolicy": "Fail", "matchConstraints": rules, **body_spec},
    }
    binding = {
        "apiVersion": f"{NATIVE}/v1",
        "kind": "ValidatingAdmissionPolicyBinding",
        "metadata": {"name": name, "labels": labels},
        "spec": {
            "policyName": name,
            "validationActions": ["Deny"] if body.enforce else ["Warn", "Audit"],
            "matchResources": not_system,
        },
    }
    notes.append("Needs Kubernetes 1.30 or newer, and no extra software")
    return Draft(filename=f"{name}.yaml", yaml=_dump(policy, binding), notes=notes)


_POD_NAME = re.compile(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?")
_POD_PREFIX = re.compile(r"[a-z0-9][a-z0-9.-]{0,251}\*")


def _names(given: list[str]) -> list[str]:
    """Pod names for an exception: exact, or the start of a name when it ends in ``*``. A name
    that is only stars is refused: leave the list empty to mean every pod of the namespace."""
    names = [n.strip() for n in given if n.strip()]
    for value in names:
        if not (_POD_NAME.fullmatch(value) or _POD_PREFIX.fullmatch(value)):
            raise PolicyError(
                f"{value[:60]!r} is not a pod name. Use a name, or the start of one followed by *"
            )
    return names


def _named(names: list[str]) -> str:
    """CEL: the pod is one of these. A pod a workload makes has no name yet when it is admitted,
    only the start of one (generateName), so both are looked at."""
    start = "(has(object.metadata.generateName) ? object.metadata.generateName : '')"
    parts = []
    for value in names:
        if value.endswith("*"):
            prefix = value[:-1]
            parts.append(
                f"object.metadata.name.startsWith('{prefix}') || {start}.startsWith('{prefix}')"
            )
        else:
            parts.append(f"object.metadata.name == '{value}'")
    return " || ".join(f"({part})" for part in parts)


class ExceptionIn(BaseModel):
    policy: str = Field(min_length=1, max_length=253)
    kind: str = Field(default="ValidatingPolicy", max_length=63)
    namespace: str = Field(min_length=1, max_length=63)
    names: list[str] = Field(default_factory=list, max_length=20)  # pod names; "*" allowed
    days: int = Field(ge=1, le=MAX_DAYS)
    reason: str = Field(min_length=3, max_length=300)


def draft_exception(body: ExceptionIn, engines: Engines, now: datetime | None = None) -> Draft:
    """A Kyverno PolicyException that ends: Kyverno deletes it at the time in its TTL label."""
    now = now or datetime.now(UTC)
    if not _NAME.fullmatch(body.namespace) or not _LABEL.fullmatch(body.policy):
        raise PolicyError("That policy or namespace name cannot be used")
    names = _names(body.names)
    ends = (now + timedelta(days=body.days)).replace(hour=0, minute=0, second=0, microsecond=0)
    name = f"{body.policy}-{body.namespace}-until-{ends:%Y%m%d}"[:63].rstrip("-")
    meta = {
        "name": name,
        "namespace": body.namespace,
        "labels": {TTL_LABEL: f"{ends:%Y-%m-%dT%H%M%SZ}"},
        "annotations": {EXPIRES: date.isoformat(ends.date()), "kubeiq.io/reason": body.reason},
    }
    resources: dict[str, Any] = {"kinds": ["Pod"], "namespaces": [body.namespace]}
    if names:
        resources["names"] = names
    notes = [
        f"Kyverno removes it on {ends:%Y-%m-%d}. After that the policy applies again",
        "Exceptions must be turned on in Kyverno (enablePolicyException) for its namespace",
    ]
    if not names:
        notes.append(f"It covers every pod in {body.namespace}: name the pods to narrow it")
    elif any(not n.endswith("*") for n in names):
        notes.append(
            "A pod made by a Deployment or a Job has no name yet when it is checked. Give the "
            "start of its name followed by *, such as web-*"
        )
    if body.kind in ("ClusterPolicy", "Policy"):
        spec: dict[str, Any] = {
            "exceptions": [{"policyName": body.policy, "ruleNames": ["*"]}],
            "match": {"any": [{"resources": resources}]},
        }
        doc = {
            "apiVersion": f"{KYVERNO}/v2",
            "kind": "PolicyException",
            "metadata": meta,
            "spec": spec,
        }
    else:
        version = engines.kyverno_cel or "v1alpha1"
        # Always the namespace: a CEL exception is matched by its conditions, not by where it
        # is stored, so without this it would excuse pods everywhere.
        conditions = [
            {
                "name": "in-namespace",
                "expression": f"object.metadata.namespace == '{body.namespace}'",
            }
        ]
        if names:
            conditions.append({"name": "named-pods", "expression": _named(names)})
        spec = {
            "policyRefs": [{"name": body.policy, "kind": body.kind}],
            "matchConditions": conditions,
        }
        doc = {
            "apiVersion": f"{KYVERNO_CEL}/{version}",
            "kind": "PolicyException",
            "metadata": meta,
            "spec": spec,
        }
    return Draft(filename=f"{name}.yaml", yaml=_dump(doc), notes=notes)
