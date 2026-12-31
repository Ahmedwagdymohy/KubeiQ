"""Alert intake: sources, how their alerts map to a workload, and what came in."""

import re
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

from kubeiq.investigations.models import UtcDatetime

SenderKind = Literal[
    "alertmanager",
    "pagerduty",
    "opsgenie",
    "falco",
    "grafana",
    "incidentio",
    "rootly",
    "jsm",
    "betterstack",
]
# Tools that sign what they send. The signing secret is theirs: KubeiQ checks each delivery
# against it. Rootly and incident.io cannot be relied on to send a header of ours, so for them
# a right signature is enough by itself (intake/senders.py).
SIGNING: frozenset[str] = frozenset({"pagerduty", "grafana", "incidentio", "rootly"})
SIGNATURE_IS_ENOUGH: frozenset[str] = frozenset({"incidentio", "rootly"})
AlertStatus = Literal["firing", "resolved"]
# What KubeiQ did with an alert:
#   received       stored, not looked at yet
#   waiting        matched, its investigation has not started yet
#   investigating  linked to a running investigation
#   diagnosed      the investigation found the problem the alert is about
#   clear          it found no problem there
#   unmatched      the labels name no cluster, namespace or workload of this source
#   skipped        over the source's hourly limit, or resolved before KubeiQ looked
#   ignored        KubeiQ sent it itself
#   failed         the cluster could not be read
#   recorded       a runtime alert: kept as a security event, no scan of the workload answers it
AlertState = Literal[
    "received",
    "waiting",
    "investigating",
    "diagnosed",
    "clear",
    "unmatched",
    "skipped",
    "ignored",
    "failed",
    "recorded",
]

_LABEL = re.compile(r"^[A-Za-z_][A-Za-z0-9_./ -]{0,62}$")
_NAMESPACE = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")
_NAME = re.compile(r"^[a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?$")


def is_namespace(value: str) -> bool:
    return bool(_NAMESPACE.fullmatch(value))


def is_name(value: str) -> bool:
    return bool(_NAME.fullmatch(value))


def _label(value: str) -> str:
    value = value.strip()
    if not _LABEL.fullmatch(value):
        raise ValueError(f"'{value[:63]}' is not a label name")
    return value


def _namespace(value: str | None) -> str | None:
    value = (value or "").strip() or None
    if value and not is_namespace(value):
        raise ValueError(f"'{value[:63]}' is not a valid namespace name")
    return value


def _workload(value: str | None) -> str | None:
    value = (value or "").strip() or None
    if value and not is_name(value):
        raise ValueError(f"'{value[:63]}' is not a valid workload name")
    return value


LabelName = Annotated[str, AfterValidator(_label)]


class SourceScope(BaseModel):
    cluster_id: str = Field(min_length=1, max_length=512)
    namespaces: list[str] = Field(default_factory=list, max_length=100)  # empty: all of them

    @field_validator("namespaces")
    @classmethod
    def _valid(cls, values: list[str]) -> list[str]:
        return list(dict.fromkeys(n for v in values if (n := _namespace(v))))


class Rule(BaseModel):
    """When ``label`` is ``value``, the alert is about this cluster, namespace or workload."""

    label: LabelName
    value: str = Field(min_length=1, max_length=256)
    cluster_id: str | None = Field(default=None, max_length=512)
    namespace: Annotated[str | None, AfterValidator(_namespace)] = None
    workload: Annotated[str | None, AfterValidator(_workload)] = None

    @model_validator(mode="after")
    def _says_something(self) -> "Rule":
        self.value = self.value.strip()
        if not self.value:
            raise ValueError("A rule needs the label's value")
        if not (self.cluster_id or self.namespace or self.workload):
            raise ValueError("A rule needs a cluster, a namespace or a workload")
        return self


class Mapping(BaseModel):
    """Which labels name the cluster, namespace and workload: the first one present wins."""

    cluster: list[LabelName] = Field(
        default_factory=lambda: ["cluster", "cluster_name"], min_length=1, max_length=8
    )
    # exported_*: what Prometheus calls the workload's own label when the exporter's label
    # took its name.
    namespace: list[LabelName] = Field(
        default_factory=lambda: ["exported_namespace", "namespace"], min_length=1, max_length=8
    )
    workload: list[LabelName] = Field(
        default_factory=lambda: [
            "deployment",
            "statefulset",
            "daemonset",
            "cronjob",
            "job_name",
            "workload",
            "exported_pod",
            "pod",
        ],
        min_length=1,
        max_length=16,
    )
    rules: list[Rule] = Field(default_factory=list, max_length=50)


class SourceIn(BaseModel):
    name: str = Field(min_length=1, max_length=60, pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._-]*$")
    kind: SenderKind
    scopes: list[SourceScope] = Field(min_length=1, max_length=50)
    mapping: Mapping = Field(default_factory=Mapping)
    use_model: bool = False
    enabled: bool = True
    # The secret the tool signs with (``SIGNING``). None keeps the saved one, "" removes it.
    signing_secret: str | None = Field(default=None, max_length=256)

    @model_validator(mode="after")
    def _consistent(self) -> "SourceIn":
        self.name = self.name.strip()
        ids = [s.cluster_id for s in self.scopes]
        if len(set(ids)) != len(ids):
            raise ValueError("Each cluster can be listed once")
        if any(r.cluster_id and r.cluster_id not in ids for r in self.mapping.rules):
            raise ValueError("A rule names a cluster this source does not cover")
        if self.signing_secret and self.signing_secret.strip() and self.kind in SIGNING:
            from kubeiq.intake import senders

            if problem := senders.signing_secret_problem(self.kind, self.signing_secret):
                raise ValueError(problem)
        if self.signing_secret and self.kind not in SIGNING:
            raise ValueError("This tool does not sign its requests")
        return self


class SourceOut(BaseModel):
    id: str
    name: str
    kind: SenderKind
    enabled: bool
    scopes: list[SourceScope]
    mapping: Mapping
    use_model: bool
    signed: bool  # signatures are checked
    hint: str  # "kiqalr_...x7Qa"
    created_by: str
    created_at: UtcDatetime
    last_used_at: UtcDatetime | None
    # Why a delivery was turned down last, so a wrong setup shows up here.
    last_refused_at: UtcDatetime | None
    last_refusal: str | None
    firing: int = 0
    unmatched: int = 0


class SourceCreated(SourceOut):
    secret: str  # shown once


class AlertOut(BaseModel):
    """An alert as people see it, limited to the clusters and namespaces they may read."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    source: str  # the source's name
    kind: SenderKind
    title: str
    summary: str | None
    severity: str | None
    status: AlertStatus
    state: AlertState
    reason: str | None
    cluster_id: str | None
    namespace: str | None
    target: str | None  # the workload the labels name, e.g. "payment"
    workload: str | None  # the one KubeiQ diagnosed, e.g. "Deployment/shop/payment"
    root_cause: str | None
    count: int
    first_seen: UtcDatetime
    last_seen: UtcDatetime
    resolved_at: UtcDatetime | None
    investigation_id: str | None
    incident_id: str | None = None  # the Watch incident on the same workload
    runtime: bool = False  # from Falco: Cluster Security shows it, under Runtime


class SourceAlertOut(AlertOut):
    """For admins on the source's page: also the labels, to adjust the mapping by."""

    labels: dict[str, str]


class Incoming(BaseModel):
    """One alert from any sender, cleaned: every text is cut, redacted and without control
    characters. Still untrusted: data to show and to look things up with."""

    key: str  # the sender's own id for it, hashed
    status: AlertStatus
    title: str
    summary: str | None = None
    severity: str | None = None
    labels: dict[str, str] = Field(default_factory=dict)
    at: datetime  # when this happened at the sender
    runtime: bool = False  # a security event, not a broken workload


class Target(BaseModel):
    """What an alert is about, after mapping."""

    cluster_id: str
    namespace: str | None  # None: a runtime alert about a node, not a pod
    kind: str | None = None  # "Deployment", when the label says so
    name: str | None = None


class Brief(BaseModel):
    """What an investigation started by alerts gets to know about them."""

    use_model: bool = False
    targets: list[Target] = Field(default_factory=list)  # empty: the whole namespace
    alerts: list[dict[str, str]] = Field(default_factory=list)
