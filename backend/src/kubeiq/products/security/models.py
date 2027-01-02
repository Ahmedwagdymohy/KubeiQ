"""What a security scan produces, the same whichever scanner found it."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from kubeiq.network.models import WorkloadCoverage

Severity = Literal["critical", "high", "medium", "low"]
SEVERITIES: tuple[Severity, ...] = ("critical", "high", "medium", "low")
WEIGHT: dict[Severity, int] = {"critical": 10, "high": 6, "medium": 3, "low": 1}
Category = Literal[
    "workload", "access", "network", "policy", "cluster", "image", "infrastructure", "node"
]
# kubeiq: what KubeiQ works out itself, from the cluster's own objects.
# The last three are results other tools left in the cluster, which KubeiQ only reads (reports.py).
Source = Literal[
    "trivy",
    "kubescape",
    "kubelinter",
    "gatekeeper",
    "kubeiq",
    "kube-bench",
    "trivy-operator",
    "policy-report",
    "kubescape-operator",
]
# Written by something in the cluster: whoever may create these objects chooses their words.
IN_CLUSTER: frozenset[str] = frozenset({"trivy-operator", "policy-report", "kubescape-operator"})


def severity_of(value: str | None) -> Severity:
    v = (value or "").lower()
    if v in ("critical", "high", "medium", "low"):
        return v  # type: ignore[return-value]
    return "low"


class Target(BaseModel):
    kind: str
    name: str
    namespace: str | None = None
    # Only on the workloads of a vulnerability: whether this one loads the package at runtime
    # (inuse.py). None: not known.
    loaded: bool | None = None

    @property
    def ref(self) -> str:
        return f"{self.namespace or '-'}/{self.kind}/{self.name}"


class Check(BaseModel):
    """One scanner's rule: Kubescape C-0013, Trivy KSV012."""

    tool: Source
    id: str
    name: str
    frameworks: list[str] = Field(default_factory=list)
    version: str = ""  # of the scanner that reported it; empty when it does not say
    by: str = ""  # a policy report names the engine that wrote it: kyverno


class Scanner(BaseModel):
    """Which scanner reported a vulnerability, and in which version."""

    tool: Source
    version: str = ""


class Accepted(BaseModel):
    """Someone decided to live with this for a while (acceptances.py). It is still listed."""

    id: str
    reason: str
    by: str
    at: datetime
    until: datetime
    scope: Literal["object", "namespace", "image"]


class FixPath(BaseModel):
    """A field to set, from the scanner: spec.template.spec.containers[0]...runAsNonRoot=true."""

    path: str
    value: str


class Finding(BaseModel):
    """One problem on one object. Reports of the same problem by several checks or scanners
    are merged into one finding that lists them all."""

    key: str
    title: str
    severity: Severity
    category: Category
    target: Target
    checks: list[Check]
    description: str = ""
    remediation: str = ""
    fixes: list[FixPath] = Field(default_factory=list)
    risk: int = 0  # severity weight raised by exposure and privilege, for ordering
    reasons: list[str] = Field(default_factory=list)  # why the risk is higher
    file: str | None = None  # a manifest scan: where it is written
    line: int | None = None
    new: bool = False  # it was not there when these scanners looked before (compare.py)
    accepted: Accepted | None = None  # set when it is read, never stored with the scan

    @property
    def tools(self) -> list[str]:
        return sorted({c.tool for c in self.checks})

    @property
    def from_cluster(self) -> bool:
        """Only reports that were read from the cluster say it: its words are not KubeiQ's."""
        return bool(self.checks) and all(c.tool in IN_CLUSTER for c in self.checks)


# What an image's maker can say (VEX) that leaves nothing to do about a vulnerability in it.
SETTLED: frozenset[str] = frozenset({"not_affected", "fixed"})


class Vulnerability(BaseModel):
    """A CVE in one image, with the workloads that run that image."""

    image: str
    id: str
    package: str
    installed: str
    fixed: str | None = None
    severity: Severity
    title: str = ""
    url: str | None = None
    workloads: list[Target] = Field(default_factory=list)
    new: bool = False  # not in at least one of these workloads before (compare.py)
    # Loaded at runtime in at least one of these workloads; False: in none; None: not known.
    loaded: bool | None = None
    # What an uploaded VEX document says about it for this image (supply.py); None: nothing.
    vex: str | None = None
    vex_note: str | None = None
    scanners: list[Scanner] = Field(default_factory=list)
    accepted: Accepted | None = None  # set when it is read, never stored with the scan

    @property
    def to_do(self) -> bool:
        """Somebody still has to look: nobody accepted it, and its maker has not settled it."""
        return self.accepted is None and self.vex not in SETTLED


class Control(BaseModel):
    """One framework control and how the cluster does on it."""

    framework: str
    id: str
    name: str
    severity: Severity
    status: Literal["passed", "failed", "skipped"]
    passed: int = 0
    failed: int = 0
    note: str | None = None  # why it was skipped


class Framework(BaseModel):
    name: str
    score: float  # 0-100, Kubescape's compliance score
    passed: int
    failed: int
    skipped: int


class ToolRun(BaseModel):
    tool: Source
    version: str
    ok: bool
    seconds: float = 0
    error: str | None = None
    notes: list[str] = Field(default_factory=list)  # it ran, but could not read all of it
    rules: str | None = None  # which edition of its rules, for scanners that download them


class PolicyRule(BaseModel):
    """One Gatekeeper constraint: a rule the cluster's own admins wrote."""

    kind: str
    name: str
    action: str  # deny, warn, dryrun or scoped
    violations: int  # how many Gatekeeper counted
    listed: int  # how many of them it names; it keeps the first ones only
    audited_at: str | None = None


class FailedImage(BaseModel):
    """An image that was not scanned."""

    image: str
    # access: the registry asked for credentials, or refused those it got.
    reason: Literal["access", "other"] = "other"


NodeState = Literal["ok", "old", "unreadable", "waiting", "missing"]


class NodeResult(BaseModel):
    """What kube-bench said about one node, or why there is nothing."""

    name: str
    state: NodeState
    finished_at: datetime | None = None
    benchmark: str | None = None
    passed: int = 0
    failed: int = 0
    manual: int = 0  # checks a person has to judge
    note: str | None = None


class NodeChecks(BaseModel):
    """kube-bench in a cluster, as of the scan (nodes.py)."""

    state: Literal["not_installed", "waiting", "ok", "old", "unreadable", "unknown"]
    note: str | None = None
    managed: bool = False  # the provider runs the control plane
    checked_at: datetime | None = None  # the oldest result that was used
    nodes: list[NodeResult] = Field(default_factory=list)


class FixedItem(BaseModel):
    """Something the scan before reported and this one does not: fixed, or the object is gone."""

    kind: Literal["finding", "vulnerabilities"]
    title: str
    severity: Severity
    target: Target


class Comparison(BaseModel):
    """This scan beside the one before. The new findings and vulnerabilities are marked, what is
    fixed is in rows of its own, so each reader sees their namespaces' only."""

    state: Literal["first", "compared", "none"]  # none: no scanner could be compared
    since: datetime | None = None  # when the scan before started
    notes: list[str] = Field(default_factory=list)  # what was left out, and why


class ScanResult(BaseModel):
    findings: list[Finding] = Field(default_factory=list)
    vulnerabilities: list[Vulnerability] = Field(default_factory=list)
    controls: list[Control] = Field(default_factory=list)
    frameworks: list[Framework] = Field(default_factory=list)
    coverage: list[WorkloadCoverage] = Field(default_factory=list)
    rules: list[PolicyRule] = Field(default_factory=list)
    images: int = 0  # images scanned for vulnerabilities
    images_failed: list[FailedImage] = Field(default_factory=list)
    compliance: float | None = None  # Kubescape's score over all frameworks scanned
    checked: int = 0  # (object, check) pairs evaluated, for the score without Kubescape
    passed_weight: int = 0
    failed_weight: int = 0
