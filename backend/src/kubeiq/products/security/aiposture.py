"""AI workloads and their posture (ADR 0076): which workloads are MCP servers, agents and model
servers, which use GPUs, and what each could reach if it were talked into misbehaving.

An agent acts on text it reads. What matters is therefore what it can reach: the network, the
Kubernetes API through its service account, the node, and the secrets in its environment.
Everything here is read from the cluster's objects by fixed rules; no model is asked.
Environment variables are read by name only, never by value.
"""

import re
from collections.abc import Callable
from typing import Any, Literal

import yaml
from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from pydantic import BaseModel

from kubeiq.clusters.kube import resource_path
from kubeiq.core.k8s import get_json
from kubeiq.network.models import UNPROTECTED, NetworkCoverage
from kubeiq.products.security.models import Severity

Role = Literal["mcp-server", "agent", "model-server", "gpu"]
ROLE_LABEL = "kubeiq.io/ai-role"  # set it on a pod template to say what a workload is
PAGE = 500
MAX_WORKLOADS = 3000
WORKLOADS = (
    ("Deployment", "deployments"),
    ("StatefulSet", "statefulsets"),
    ("DaemonSet", "daemonsets"),
)
GPU_RESOURCES = ("nvidia.com/gpu", "amd.com/gpu", "gpu.intel.com/", "habana.ai/gaudi")

_MCP = re.compile(r"(^|[-_/.])mcp([-_/.:]|$)")
_MODEL_SERVERS = (
    "vllm", "ollama", "text-generation-inference", "text-embeddings-inference", "tritonserver",
    "kserve", "tensorflow/serving", "tfserving", "torchserve", "llama.cpp", "llama-cpp", "localai",
    "nvcr.io/nim/", "lmcache", "ray-llm", "sglang", "litellm", "mlserver", "bentoml", "xinference",
)  # fmt: skip
_AGENTS = (
    "langgraph", "langchain", "crewai", "autogen", "kagent", "openhands", "dify", "flowise",
    "llamaindex", "llama-index", "semantic-kernel", "agentgateway", "letta", "n8n",
)  # fmt: skip
_MODEL_KEYS = re.compile(
    r"^(OPENAI|ANTHROPIC|AZURE_OPENAI|GEMINI|GOOGLE_GENAI|MISTRAL|COHERE|GROQ|OPENROUTER|"
    r"HUGGINGFACE|HF|LANGCHAIN|LANGSMITH|LITELLM)_[A-Z_]*(KEY|TOKEN)$"
)
# Declared by an operator: API group -> resource -> what it is.
DECLARED: dict[str, dict[str, Role]] = {
    "kagent.dev": {
        "agents": "agent",
        "toolservers": "mcp-server",
        "mcpservers": "mcp-server",
        "remotemcpservers": "mcp-server",
    },
    "serving.kserve.io": {"inferenceservices": "model-server"},
}


class PostureCheck(BaseModel):
    id: str
    severity: Severity
    title: str
    detail: str
    fix: str
    fix_yaml: str | None = None  # a file to review and apply yourself


class AiWorkload(BaseModel):
    kind: str
    name: str
    namespace: str
    role: Role
    why: str  # what made KubeiQ call it that
    images: list[str] = []
    gpus: int = 0
    service_account: str = "default"
    exposed: bool = False
    secrets: int = 0  # Secrets it mounts or reads into its environment, by name
    checks: list[PostureCheck] = []


class Declared(BaseModel):
    kind: str
    name: str
    namespace: str | None = None
    role: Role


class AiPosture(BaseModel):
    workloads: list[AiWorkload] = []
    declared: list[Declared] = []
    notes: list[str] = []


# --- what it is ------------------------------------------------------------------------------


def _containers(spec: dict[str, Any]) -> list[dict[str, Any]]:
    return (spec.get("containers") or []) + (spec.get("initContainers") or [])


def gpus(spec: dict[str, Any]) -> int:
    total = 0
    for container in spec.get("containers") or []:
        limits = (container.get("resources") or {}).get("limits") or {}
        for key, value in limits.items():
            if key.startswith(GPU_RESOURCES):
                try:
                    total += int(str(value))
                except ValueError:
                    total += 1
    return total


def _repository(image: str) -> str:
    """The image without its tag or digest."""
    name = image.split("@", 1)[0]
    last = name.rsplit("/", 1)[-1]
    return name[: len(name) - len(last)] + last.split(":", 1)[0]


def classify(name: str, labels: dict[str, str], spec: dict[str, Any]) -> tuple[Role, str] | None:
    """What a workload is and why, or None for everything that is not an AI workload."""
    said = labels.get(ROLE_LABEL)
    if said in ("mcp-server", "agent", "model-server"):
        return said, f"Labelled {ROLE_LABEL}"  # type: ignore[return-value]
    component = labels.get("app.kubernetes.io/component", "").lower()
    images = [str(c.get("image") or "").lower() for c in spec.get("containers") or []]
    repos = [_repository(i) for i in images]
    if (
        component in ("mcp-server", "mcp")
        or _MCP.search(name)
        or any(_MCP.search(r) for r in repos)
    ):
        return "mcp-server", "Its name or image says MCP"
    for repo in repos:
        if hit := next((m for m in _MODEL_SERVERS if m in repo), None):
            return "model-server", f"Runs {hit.strip('/')}"
    for repo in repos:
        if hit := next((m for m in _AGENTS if m in repo), None):
            return "agent", f"Runs {hit}"
    if component in ("agent", "ai-agent"):
        return "agent", "Labelled as an agent"
    keys = sorted(
        {
            str(e.get("name"))
            for c in spec.get("containers") or []
            for e in c.get("env") or []
            if _MODEL_KEYS.match(str(e.get("name") or ""))
        }
    )
    if keys:
        return "agent", f"Holds a model API key ({keys[0]})"
    if gpus(spec):
        return "gpu", "Uses a GPU"
    return None


# --- what it can reach -------------------------------------------------------------------------


class Reach(BaseModel):
    """What a service account may do, as far as it matters for an agent."""

    admin: bool = False
    secrets: bool = False
    exec: bool = False
    any_rule: bool = False


def _has(values: Any, *wanted: str) -> bool:
    found = {str(v) for v in values or []}
    return "*" in found or bool(found & set(wanted))


def reach_of(rules: list[dict[str, Any]], cluster_wide: bool) -> Reach:
    reach = Reach(any_rule=bool(rules))
    for rule in rules:
        if rule.get("nonResourceURLs") and not rule.get("resources"):
            continue
        core = _has(rule.get("apiGroups"), "")
        verbs, resources = rule.get("verbs"), rule.get("resources")
        if cluster_wide and "*" in (verbs or []) and "*" in (resources or []) and core:
            reach.admin = True
        if core and _has(resources, "secrets") and _has(verbs, "get", "list", "watch"):
            reach.secrets = True
        if core and _has(resources, "pods/exec", "pods/attach") and _has(verbs, "create", "get"):
            reach.exec = True
    return reach


class Rbac:
    """The cluster's roles and bindings, read once; ``reach(namespace, account)`` answers."""

    def __init__(self, lister: Callable[[str, str], list[dict[str, Any]]]) -> None:
        group = "rbac.authorization.k8s.io"
        self.roles = {
            (r["metadata"].get("namespace"), r["metadata"]["name"]): r.get("rules") or []
            for r in lister(group, "roles") + lister(group, "clusterroles")
        }
        self.bindings = lister(group, "rolebindings") + lister(group, "clusterrolebindings")

    def reach(self, namespace: str, account: str) -> Reach:
        total = Reach()
        groups = {
            "system:serviceaccounts",
            f"system:serviceaccounts:{namespace}",
            "system:authenticated",
        }
        for binding in self.bindings:
            where = binding["metadata"].get("namespace")  # None: a ClusterRoleBinding
            if where is not None and where != namespace:
                continue
            for subject in binding.get("subjects") or []:
                kind, name = subject.get("kind"), subject.get("name")
                mine = (
                    kind == "ServiceAccount"
                    and name == account
                    and (subject.get("namespace") or where) == namespace
                ) or (kind == "Group" and name in groups)
                if not mine:
                    continue
                ref = binding.get("roleRef") or {}
                key = (where if ref.get("kind") == "Role" else None, ref.get("name"))
                found = reach_of(self.roles.get(key, []), cluster_wide=where is None)
                total = Reach(
                    admin=total.admin or found.admin,
                    secrets=total.secrets or found.secrets,
                    exec=total.exec or found.exec,
                    any_rule=total.any_rule or found.any_rule,
                )
        return total


def egress_policy(namespace: str, name: str, labels: dict[str, str]) -> str:
    """A NetworkPolicy that lets the workload resolve names and reach nothing else. Each
    address it really needs is then added on purpose."""
    policy = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": f"{name}-egress"[:63], "namespace": namespace},
        "spec": {
            "podSelector": {"matchLabels": labels},
            "policyTypes": ["Egress"],
            "egress": [
                {
                    "to": [
                        {
                            "namespaceSelector": {
                                "matchLabels": {"kubernetes.io/metadata.name": "kube-system"}
                            },
                            "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
                        }
                    ],
                    "ports": [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}],
                }
            ],
        },
    }
    return str(yaml.safe_dump(policy, sort_keys=False))


_WHO = {
    "mcp-server": "MCP server",
    "agent": "agent",
    "model-server": "model server",
    "gpu": "workload",
}


def checks(
    workload: AiWorkload,
    spec: dict[str, Any],
    labels: dict[str, str],
    reach: Reach | None,
    egress: str | None,
) -> list[PostureCheck]:
    """Everything this workload could reach that it should not need. Worst first."""
    who = _WHO[workload.role]
    acts = workload.role in ("mcp-server", "agent")  # it does things because of text it reads
    found: list[PostureCheck] = []

    def add(
        id_: str, severity: Severity, title: str, detail: str, fix: str, file: str | None = None
    ) -> None:
        found.append(
            PostureCheck(
                id=id_, severity=severity, title=title, detail=detail, fix=fix, fix_yaml=file
            )
        )

    if reach and reach.admin:
        add(
            "sa-admin",
            "critical",
            "Its service account can do anything in the cluster",
            f"Whoever controls this {who}, or the text it reads, controls the cluster.",
            "Bind the service account to a role with only the verbs and resources it uses.",
        )
    elif reach and reach.secrets:
        add(
            "sa-secrets",
            "high",
            "Its service account can read Secrets",
            f"A prompt that makes this {who} call the Kubernetes API can read every Secret "
            "that role covers.",
            "Remove secrets from the role, or name the one Secret it needs with resourceNames.",
        )
    if reach and reach.exec and not reach.admin:
        add(
            "sa-exec",
            "high",
            "Its service account can run commands in other pods",
            "pods/exec is a way into every workload the role covers.",
            "Remove pods/exec from the role unless running commands is its purpose.",
        )
    if reach and not reach.any_rule and spec.get("automountServiceAccountToken") is not False:
        add(
            "sa-token",
            "low",
            "A Kubernetes token it does not use is mounted",
            "Its service account has no permissions, but the token is still in the pod.",
            "Set automountServiceAccountToken: false on the pod.",
        )
    if egress in UNPROTECTED and not spec.get("hostNetwork"):
        add(
            "egress-open",
            "high" if acts else "medium",
            "It can reach any address",
            (
                f"No network policy limits what this {who} connects to. If it is talked into "
                "sending data somewhere, nothing stops it."
                if acts
                else "No network policy limits what it connects to."
            ),
            "Add a policy that allows only name lookups, then the addresses it needs.",
            egress_policy(workload.namespace, workload.name, labels) if labels else None,
        )
    containers = _containers(spec)
    context = spec.get("securityContext") or {}
    if any((c.get("securityContext") or {}).get("privileged") for c in containers):
        add(
            "privileged",
            "critical",
            "It runs privileged",
            "A privileged container has the node's devices and can leave its sandbox.",
            "Remove privileged: true. For a GPU, request it as a resource instead.",
        )
    if spec.get("hostNetwork") or spec.get("hostPID"):
        add(
            "host-namespaces",
            "high",
            "It shares the node's network or processes",
            "It can see or reach what other pods on the node do, and network policies do not "
            "apply to it.",
            "Remove hostNetwork and hostPID.",
        )
    paths = [v["hostPath"].get("path") for v in spec.get("volumes") or [] if v.get("hostPath")]
    if paths:
        add(
            "host-path",
            "high",
            "It mounts a folder of the node",
            f"{', '.join(str(p) for p in paths[:3])}. What it writes there, other pods on the "
            "node may run or read.",
            "Use a PersistentVolumeClaim for model files and caches.",
        )
    nonroot = context.get("runAsNonRoot") is True
    if not all((c.get("securityContext") or {}).get("runAsNonRoot", nonroot) for c in containers):
        add(
            "root",
            "medium",
            "It may run as root",
            "Nothing requires a non-root user. Code the model is talked into running would be "
            "root in the container."
            if acts
            else "Nothing requires a non-root user.",
            "Set runAsNonRoot: true and a runAsUser.",
        )
    from_secrets = sorted(
        {
            str(((e.get("valueFrom") or {}).get("secretKeyRef") or {}).get("name"))
            for c in containers
            for e in c.get("env") or []
            if (e.get("valueFrom") or {}).get("secretKeyRef")
        }
        | {
            str((f.get("secretRef") or {}).get("name"))
            for c in containers
            for f in c.get("envFrom") or []
            if f.get("secretRef")
        }
    )
    article = "An" if who == "agent" else "A"
    if from_secrets and acts:
        add(
            "secret-env",
            "medium",
            "Secrets are in its environment",
            f"From {', '.join(from_secrets[:4])}. {article} {who} that can be made to print "
            "its environment gives them away.",
            "Mount them as files only the process reads, or fetch short-lived credentials.",
        )
    if workload.exposed and workload.role in ("mcp-server", "model-server"):
        add(
            "exposed",
            "high",
            "It can be reached from outside the cluster",
            f"A LoadBalancer, NodePort or Ingress leads to it. A {who} often has no sign-in "
            "of its own.",
            "Keep it inside the cluster, or put a gateway that checks identity in front.",
        )
    order = ["critical", "high", "medium", "low"]
    return sorted(found, key=lambda c: order.index(c.severity))


# --- reading -------------------------------------------------------------------------------------


def read(
    api: ApiClient,
    coverage: Callable[[ApiClient], NetworkCoverage] | None = None,
    exposed: Callable[[ApiClient], set[str]] | None = None,
) -> AiPosture:
    """The AI workloads of the cluster with their checks. ``coverage`` and ``exposed`` are the
    platform's readers of network policies and of what is reachable from outside."""
    out = AiPosture()

    def lister(group: str, resource: str, version: str = "v1") -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        token = ""
        while len(items) < MAX_WORKLOADS:
            query = [("limit", str(PAGE))] + ([("continue", token)] if token else [])
            page = get_json(api, resource_path(group, version, resource), query)
            items += page.get("items") or []
            token = (page.get("metadata") or {}).get("continue") or ""
            if not token:
                break
        return items

    found: list[tuple[AiWorkload, dict[str, Any], dict[str, str]]] = []
    for kind, resource in WORKLOADS:
        try:
            objects = lister("apps", resource)
        except ApiException:
            out.notes.append(f"KubeiQ could not read the cluster's {resource}")
            continue
        for obj in objects:
            meta = obj.get("metadata") or {}
            template = (obj.get("spec") or {}).get("template") or {}
            spec = template.get("spec") or {}
            labels = (template.get("metadata") or {}).get("labels") or {}
            what = classify(str(meta.get("name") or ""), labels, spec)
            if what is None:
                continue
            secret_names = {
                str(v["secret"].get("secretName"))
                for v in spec.get("volumes") or []
                if v.get("secret")
            }
            for container in _containers(spec):
                for env in container.get("env") or []:
                    ref = (env.get("valueFrom") or {}).get("secretKeyRef")
                    if ref:
                        secret_names.add(str(ref.get("name")))
                for source in container.get("envFrom") or []:
                    if source.get("secretRef"):
                        secret_names.add(str(source["secretRef"].get("name")))
            workload = AiWorkload(
                kind=kind,
                name=str(meta.get("name") or ""),
                namespace=str(meta.get("namespace") or ""),
                role=what[0],
                why=what[1],
                images=[str(c.get("image") or "") for c in spec.get("containers") or []],
                gpus=gpus(spec),
                service_account=str(spec.get("serviceAccountName") or "default"),
                secrets=len(secret_names),
            )
            found.append((workload, spec, labels))

    if found:
        rbac: Rbac | None = None
        try:
            rbac = Rbac(lister)
        except ApiException:
            out.notes.append("KubeiQ could not read roles, so service account checks are missing")
        egress: dict[str, str] = {}
        if coverage is not None:
            try:
                egress = {w.ref: w.egress.state for w in coverage(api).workloads}
            except Exception:
                out.notes.append(
                    "KubeiQ could not read network policies, so egress checks are missing"
                )
        outside: set[str] = set()
        if exposed is not None:
            try:
                outside = exposed(api)
            except Exception:
                out.notes.append("KubeiQ could not read Services, so exposure checks are missing")
        for workload, spec, labels in found:
            ref = f"{workload.kind}/{workload.namespace}/{workload.name}"
            workload.exposed = ref in outside
            reach = rbac.reach(workload.namespace, workload.service_account) if rbac else None
            workload.checks = checks(workload, spec, labels, reach, egress.get(ref))
            out.workloads.append(workload)

    # What an operator was told to run, whether or not it is running.
    try:
        groups = {
            str(g.get("name")): str((g.get("preferredVersion") or {}).get("version"))
            for g in get_json(api, "/apis").get("groups") or []
        }
    except ApiException:
        groups = {}
    for group, kinds in DECLARED.items():
        if group not in groups:
            continue
        for resource, role in kinds.items():
            try:
                objects = lister(group, resource, groups[group])
            except ApiException:
                continue
            for obj in objects[:PAGE]:
                meta = obj.get("metadata") or {}
                out.declared.append(
                    Declared(
                        kind=str(obj.get("kind") or resource),
                        name=str(meta.get("name") or ""),
                        namespace=meta.get("namespace"),
                        role=role,
                    )
                )
    weight = {"critical": 1000, "high": 100, "medium": 10, "low": 1}
    out.workloads.sort(
        key=lambda w: (-sum(weight[c.severity] for c in w.checks), w.namespace, w.name)
    )
    return out


def scoped(posture: AiPosture, namespaces: set[str] | None) -> AiPosture:
    if namespaces is None:
        return posture
    return AiPosture(
        workloads=[w for w in posture.workloads if w.namespace in namespaces],
        declared=[d for d in posture.declared if d.namespace in namespaces],
        notes=posture.notes,
    )
