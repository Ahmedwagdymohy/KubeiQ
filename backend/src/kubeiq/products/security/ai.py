"""AI on top of the scanners: a plain summary of the cluster's security, and a fix for one
finding written against the live object. Detectors first, then the model (ADR 0005): the
scanners decide what is wrong; the model explains, prioritizes and drafts the change.

The model never changes the cluster. A fix is a patch and a complete ``kubectl patch`` command
the user reviews; applying it goes through Cluster Manager, where ADR 0009 applies.
"""

import asyncio
import json
import re
from collections import Counter
from collections.abc import Sequence
from typing import Any

import yaml
from kubernetes.client import (
    ApiClient,
    AppsV1Api,
    BatchV1Api,
    CoreV1Api,
    RbacAuthorizationV1Api,
)
from pydantic import BaseModel, Field, ValidationError

from kubeiq.agent import vetting
from kubeiq.agent.llm import LLMClient
from kubeiq.agent.untrusted import Fence
from kubeiq.core.k8s import REQUEST_TIMEOUT
from kubeiq.products.security.models import IN_CLUSTER, SEVERITIES, Finding, Target, Vulnerability
from kubeiq.security.redaction import redact

MAX_OBJECT_CHARS = 12_000


class Priority(BaseModel):
    title: str
    why: str
    target: str | None = None


class PostureSummary(BaseModel):
    headline: str = Field(description="One sentence: the cluster's security in plain words")
    summary: str
    priorities: list[Priority] = Field(default_factory=list)
    quick_wins: list[str] = Field(default_factory=list)
    model: str | None = None  # which model answered
    fell_back: bool = False  # in place of the one chosen for this


class FindingFix(BaseModel):
    summary: str
    patch: dict[str, Any] | None = None  # strategic merge patch for the object
    command: str | None = None  # built by KubeiQ from the patch, complete
    steps: list[str] = Field(default_factory=list)  # when no patch can do it (RBAC, images)
    caution: str | None = None  # what the change could break
    model: str | None = None  # which model answered
    fell_back: bool = False  # in place of the one chosen for this


SUMMARY_PROMPT = """\
You are a Kubernetes security engineer. Below are the results of a security scan of one cluster
by Trivy and Kubescape: the score, counts, framework scores, the highest-risk findings (already
ranked: severity, raised for exposure and privileges) and the worst image vulnerabilities.

Reply with ONE JSON object and nothing else:
{
  "headline": "one sentence on the cluster's security, plain words",
  "summary": "two to four sentences: the main risks and what they mean for this cluster",
  "priorities": [{"title": "what to fix", "why": "why first, in this cluster",
                  "target": "namespace/Kind/name or null"}],
  "quick_wins": ["changes that are cheap and remove many findings at once"]
}

Rules:
- At most 5 priorities, most important first. Prefer exposed and privileged workloads and
  critical CVEs with a fix over theoretical issues; mention Kubernetes' own system objects only
  when they really matter.
- Ground every statement in the data given; never invent objects or numbers.
"""

FIX_PROMPT = """\
You are a Kubernetes security engineer. Write the change that fixes one finding on one object.
You get the finding (from Trivy or Kubescape, with the fields the scanner wants changed) and the
object as it is now (redacted).

Reply with ONE JSON object and nothing else:
{
  "summary": "one or two sentences: what the change does",
  "patch": <a strategic merge patch for this object as a JSON object, or null>,
  "steps": ["only when a patch cannot fix it (RBAC design, image rebuild): short steps"],
  "caution": "what the change could break and how to check, or null"
}

Rules:
- The patch must apply to this exact object: same kind, the real container names (containers
  are merged by name), only the fields needed. Never include status or metadata other than
  what must change.
- Pick safe values: runAsNonRoot true with a non-root runAsUser only when the image supports
  it (say so in caution), seccompProfile RuntimeDefault, drop ALL capabilities,
  allowPrivilegeEscalation false. For resource limits use the current requests or small
  sensible values and say how to tune them.
- Secrets appear as [REDACTED]; never ask for them.
- A finding about network policies or mutual TLS is not fixed on this object: patch null, and
  steps that name the policy to add, what it must still allow (DNS, the callers that exist) and
  how to try it on one workload first. A Gatekeeper finding is a rule this cluster's admins wrote:
  follow its message, never suggest turning the rule off.
"""


def _json(text: str | None) -> dict[str, Any]:
    if not text:
        raise ValueError("empty reply")
    cleaned = re.sub(r"```(?:json)?", "", text).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object in reply")
    data = json.loads(cleaned[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("reply is not an object")
    return data


async def _ask(llm: LLMClient, system: str, content: str) -> tuple[dict[str, Any], Fence]:
    """The reply, and the fence the facts were sent in (ADR 0040): names, annotations, env values
    and scanner text are written by whoever owns the object, not by KubeiQ."""
    fence = Fence()
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system + fence.rule},
        {"role": "user", "content": fence.wrap("scan results", redact(content))},
    ]
    reply = await llm.complete(messages)
    try:
        return _json(reply.content), fence
    except (ValueError, json.JSONDecodeError):
        messages += [
            reply.as_message(),
            {"role": "user", "content": "Reply again with only the JSON object described above."},
        ]
        return _json((await llm.complete(messages)).content), fence


def _title(finding: Finding) -> str:
    if finding.target.kind == "Node":
        return "A CIS Benchmark check of a node"
    if finding.from_cluster:
        return "A result read from a report in the cluster"
    return finding.title


def _by_severity(found: Sequence[Finding | Vulnerability]) -> dict[str, int]:
    counts = Counter(f.severity for f in found)
    return {s: counts.get(s, 0) for s in SEVERITIES}


def summary_input(
    score: int | None,
    summary: dict[str, Any],
    findings: list[Finding],
    vulnerabilities: list[Vulnerability],
) -> str:
    """``findings`` and ``vulnerabilities``: all that are open. The counts are of those."""
    facts = {
        "score": score,
        "findings_by_severity": _by_severity(findings),
        "vulnerabilities_by_severity": _by_severity(vulnerabilities),
        "fixable_vulnerabilities": sum(1 for v in vulnerabilities if v.fixed),
        "frameworks": [
            {"name": f["name"], "score": f["score"]} for f in summary.get("frameworks") or []
        ],
        "top_findings": [
            {
                # kube-bench's words come from a pod's log, and a report in the cluster from
                # whoever may create one: others may write both.
                "title": _title(f),
                "severity": f.severity,
                "object": f.target.ref,
                "risk": f.risk,
                "why_ranked": f.reasons,
                "checks": [f"{c.tool}:{c.id}" for c in f.checks],
            }
            for f in findings[:20]
        ],
        "worst_vulnerabilities": [
            {
                "id": v.id,
                "severity": v.severity,
                "image": v.image,
                "package": v.package,
                "fixed_in": v.fixed,
                "workloads": [w.ref for w in v.workloads][:5],
            }
            for v in vulnerabilities[:15]
        ],
    }
    return json.dumps(facts, indent=1)


async def summarize(llm: LLMClient, content: str) -> PostureSummary:
    data, _ = await _ask(llm, SUMMARY_PROMPT, content)
    try:
        result = PostureSummary.model_validate(data)
    except ValidationError as exc:
        raise ValueError("The AI reply was not usable") from exc
    result.priorities = result.priorities[:5]
    return result


_READERS: dict[str, tuple[type, str, bool]] = {
    "Deployment": (AppsV1Api, "read_namespaced_deployment", True),
    "StatefulSet": (AppsV1Api, "read_namespaced_stateful_set", True),
    "DaemonSet": (AppsV1Api, "read_namespaced_daemon_set", True),
    "Job": (BatchV1Api, "read_namespaced_job", True),
    "CronJob": (BatchV1Api, "read_namespaced_cron_job", True),
    "Pod": (CoreV1Api, "read_namespaced_pod", True),
    "ServiceAccount": (CoreV1Api, "read_namespaced_service_account", True),
    "Service": (CoreV1Api, "read_namespaced_service", True),
    "Role": (RbacAuthorizationV1Api, "read_namespaced_role", True),
    "RoleBinding": (RbacAuthorizationV1Api, "read_namespaced_role_binding", True),
    "ClusterRole": (RbacAuthorizationV1Api, "read_cluster_role", False),
    "ClusterRoleBinding": (RbacAuthorizationV1Api, "read_cluster_role_binding", False),
}


def read_object(api: ApiClient, target: Target) -> dict[str, Any] | None:
    """The object as a plain dict without status and managed fields, or None for kinds the
    fixer does not read (Secrets are never read)."""
    reader = _READERS.get(target.kind)
    if reader is None:
        return None
    cls, method, namespaced = reader
    call = getattr(cls(api), method)
    args = (target.name, target.namespace) if namespaced else (target.name,)
    obj = api.sanitize_for_serialization(call(*args, _request_timeout=REQUEST_TIMEOUT))
    if not isinstance(obj, dict):
        return None
    obj.pop("status", None)
    meta = obj.get("metadata") or {}
    for key in ("managedFields", "resourceVersion", "uid", "generation", "creationTimestamp"):
        meta.pop(key, None)
    (meta.get("annotations") or {}).pop("kubectl.kubernetes.io/last-applied-configuration", None)
    return obj


def patch_command(target: Target, patch: dict[str, Any]) -> str:
    where = f" -n {target.namespace}" if target.namespace else ""
    body = json.dumps(patch, separators=(",", ":")).replace("'", "'\\''")
    return f"kubectl patch {target.kind.lower()} {target.name}{where} --type=strategic -p '{body}'"


def _containers(obj: dict[str, Any]) -> set[str]:
    spec = obj.get("spec") or {}
    for path in (("template", "spec"), ("jobTemplate", "spec", "template", "spec"), ()):
        node: Any = spec
        for key in path:
            node = (node or {}).get(key)
        if isinstance(node, dict) and node.get("containers"):
            return {
                str(c.get("name")) for c in node["containers"] + (node.get("initContainers") or [])
            }
    return set()


def _patched_containers(patch: Any) -> set[str]:
    names: set[str] = set()
    if isinstance(patch, dict):
        for key, value in patch.items():
            if key in ("containers", "initContainers") and isinstance(value, list):
                names.update(str(c.get("name")) for c in value if isinstance(c, dict))
            else:
                names |= _patched_containers(value)
    return names


_POD_SPEC = re.compile(r"^spec\.(jobTemplate\.spec\.)?(template\.spec\.)?")
_LISTED = re.compile(r"\[[^\]]*\]")
# What a hardening patch may set without the finding naming it, as a path inside the pod spec.
# The value must also be the safer one (``_weakens``).
_HARDENING = re.compile(
    r"^(?:"
    r"(?:(?:containers|initContainers)\.)?securityContext\.[A-Za-z.]+"
    r"|(?:containers|initContainers)\.(?:name|imagePullPolicy)"
    r"|(?:containers|initContainers)\.resources\.(?:limits|requests)\.[^.]+"
    r"|automountServiceAccountToken|hostPID|hostIPC|hostNetwork"
    r")$"
)
_META = re.compile(
    r"^(?:spec\.(?:jobTemplate\.spec\.)?template\.)?metadata\.(?:labels|annotations)\."
)


def _leaves(node: Any, path: str = "") -> list[tuple[str, Any]]:
    """Every value a patch sets, with where: ``containers.securityContext.runAsNonRoot``."""
    if isinstance(node, dict) and node:
        return [
            leaf
            for key, value in node.items()
            for leaf in _leaves(value, f"{path}.{key}" if path else str(key))
        ]
    if isinstance(node, list) and node and all(isinstance(item, dict) for item in node):
        return [leaf for item in node for leaf in _leaves(item, path)]
    return [(path, node)]


def _weakens(field: str, value: Any) -> bool:
    """Would setting this make the object less safe? A fix never does."""
    name = field.rsplit(".", 1)[-1]
    if name in ("privileged", "allowPrivilegeEscalation", "hostPID", "hostIPC", "hostNetwork"):
        return value is not False
    if name == "automountServiceAccountToken":
        return value is not False
    if name in ("runAsNonRoot", "readOnlyRootFilesystem"):
        return value is not True
    if name == "runAsUser":
        return not isinstance(value, int) or isinstance(value, bool) or value <= 0
    if ".capabilities." in f".{field}" and not field.endswith("capabilities.drop"):
        return True  # capabilities.add
    if "seccompProfile" in field or "appArmorProfile" in field:
        return name == "type" and value not in ("RuntimeDefault", "Localhost")
    if "pod-security.kubernetes.io/" in field:
        return value not in ("restricted", "baseline", "latest")
    return name in ("procMount", "sysctls", "seLinuxOptions", "windowsOptions") or (
        "seLinuxOptions" in field or "sysctls" in field or "windowsOptions" in field
    )


def _repository(image: str) -> str:
    image = image.split("@", 1)[0]
    head, _, tail = image.rpartition("/")
    return f"{head}/{tail.split(':', 1)[0]}" if head else tail.split(":", 1)[0]


def beyond_the_finding(patch: dict[str, Any], finding: Finding, obj: dict[str, Any]) -> str | None:
    """The first field of a model's patch that is more than this finding is about, or None.

    A patch may set the fields the scanner named, and the few a hardening change needs (security
    context, limits, the host switches, to their safer value). An image only when the scanner
    named it, and then only another tag or digest of an image the object already runs.
    """
    named = {_LISTED.sub("", fix.path) for fix in finding.fixes}
    images = {_repository(image) for path, image in _leaves(obj) if path.endswith(".image")}
    for path, value in _leaves(patch):
        if _META.match(path):
            if _weakens(path, value):
                return path
            continue
        inside = _POD_SPEC.sub("", path)
        asked = any(path == name or path.startswith(name + ".") for name in named)
        if inside.endswith(".image"):
            if not asked or not isinstance(value, str) or _repository(value) not in images:
                return path
            continue
        if _weakens(inside, value) or not (asked or _HARDENING.match(inside)):
            return path
    return None


async def fix(llm: LLMClient, api: ApiClient, finding: Finding) -> FindingFix:
    if finding.target.kind == "Node":
        # Its text comes from a pod's log, and the change is made on the node, not with kubectl.
        raise ValueError("This is changed on the node. The steps in the finding say how")
    obj = await asyncio.to_thread(read_object, api, finding.target)
    text = yaml.safe_dump(obj, sort_keys=False)[:MAX_OBJECT_CHARS] if obj else "(not available)"
    # A report in the cluster is written by whoever may create one there: the model gets the
    # check's number and the object, never those words.
    own = not finding.from_cluster
    facts = {
        "finding": _title(finding),
        "severity": finding.severity,
        "object": finding.target.ref,
        "checks": [
            f"{c.tool}:{c.id} {c.name}" if c.tool not in IN_CLUSTER else f"{c.tool}:{c.id}"
            for c in finding.checks
        ],
        "description": finding.description[:1500] if own else "",
        "scanner_remediation": finding.remediation[:1500] if own else "",
        "fields_to_change": [f"{f.path} = {f.value or '<choose>'}" for f in finding.fixes][:20],
    }
    data, fence = await _ask(llm, FIX_PROMPT, json.dumps(facts, indent=1) + "\n\nObject:\n" + text)
    patch = data.get("patch") if isinstance(data.get("patch"), dict) else None
    if fence.injections:
        # The object or the scanner's text talks to the model. Its patch is not shown: the
        # finding's own steps still are.
        raise ValueError(
            "This object holds text addressed to the AI, so no AI fix is offered for it. "
            "Follow the steps in the finding"
        )
    if finding.checks and all(c.tool == "kubeiq" for c in finding.checks):
        patch = None  # what is missing is another object, a policy
    if patch and obj is not None:
        unknown = _patched_containers(patch) - _containers(obj)
        if unknown:
            # A patch for containers that do not exist would add new, broken containers.
            names = ", ".join(sorted(unknown))
            raise ValueError(f"The AI patch names containers this object does not have: {names}")
        more = beyond_the_finding(patch, finding, obj)
        if more:
            # Not shown, as YAML or as a command: a hostile line the first check missed could
            # otherwise still propose another image or a host switch.
            raise ValueError(
                f"The AI patch changes more than this finding is about ({more}). "
                "Follow the steps in the finding"
            )
    try:
        result = FindingFix(
            summary=str(data.get("summary") or ""),
            patch=patch,
            steps=[str(s) for s in data.get("steps") or []][:8],
            caution=data.get("caution") or None,
        )
    except ValidationError as exc:
        raise ValueError("The AI reply was not usable") from exc
    if patch and obj is not None:
        command = patch_command(finding.target, patch)
        # The same check as every command a model has a hand in. A patch it fails (a quote in a
        # value, for one) is still shown as YAML; it is only not offered as a line to paste.
        result.command = vetting.keep(command, text)
    return result
