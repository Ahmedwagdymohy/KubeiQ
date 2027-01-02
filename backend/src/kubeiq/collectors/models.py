"""Typed evidence produced by collectors and consumed by detectors.

Every item carries a ``ref`` like ``Pod/default/payment-7f9`` so findings can point back to it.
"""

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


def make_ref(kind: str, namespace: str | None, name: str) -> str:
    return f"{kind}/{namespace}/{name}" if namespace else f"{kind}/{name}"


class Scope(BaseModel):
    cluster_id: str
    namespace: str | None = None  # None = all namespaces


class EnvSource(StrEnum):
    VALUE = "value"
    SECRET = "secret"  # noqa: S105 - enum label, not a credential
    CONFIG_MAP = "configMap"
    FIELD = "field"
    RESOURCE = "resource"


class EnvVar(BaseModel):
    name: str
    source: EnvSource
    value: str | None = None  # literal values only, already redacted
    ref: str | None = None  # e.g. "db-credentials/password" for secret/configMap refs
    optional: bool = False


class Probe(BaseModel):
    kind: Literal["http-get", "tcp", "exec", "grpc", "unknown"]
    port: int | str | None = None
    path: str | None = None
    summary: str


class ContainerSnapshot(BaseModel):
    name: str
    image: str
    init: bool = False
    ready: bool = False
    restart_count: int = 0
    state: Literal["running", "waiting", "terminated", "unknown"] = "unknown"
    reason: str | None = None
    message: str | None = None
    exit_code: int | None = None
    last_reason: str | None = None
    last_exit_code: int | None = None
    last_finished_at: datetime | None = None
    last_started_at: datetime | None = None
    started_at: datetime | None = None  # the run in progress
    requests: dict[str, str] = Field(default_factory=dict)
    limits: dict[str, str] = Field(default_factory=dict)
    env: list[EnvVar] = Field(default_factory=list)
    env_from: list[str] = Field(default_factory=list)  # e.g. "secret/app-env"
    ports: list[int] = Field(default_factory=list)
    mounts: list[str] = Field(default_factory=list)  # e.g. "config:/etc/worker"
    liveness_probe: Probe | None = None
    readiness_probe: Probe | None = None


class Condition(BaseModel):
    type: str
    status: str
    reason: str | None = None
    message: str | None = None
    since: datetime | None = None  # last transition


class PodSnapshot(BaseModel):
    ref: str
    name: str
    namespace: str
    phase: str
    node: str | None = None
    owner: str | None = None  # e.g. "ReplicaSet/payment-7f9c"
    labels: dict[str, str] = Field(default_factory=dict)
    conditions: list[Condition] = Field(default_factory=list)
    containers: list[ContainerSnapshot] = Field(default_factory=list)
    volumes: list[str] = Field(default_factory=list)  # e.g. "config: configMap/worker-config"
    reason: str | None = None
    message: str | None = None
    created_at: datetime | None = None
    unhealthy: bool = False


class EventRecord(BaseModel):
    ref: str
    type: str
    reason: str
    message: str
    involved: str
    count: int = 1
    first_seen: datetime | None = None
    last_seen: datetime | None = None


class WorkloadSnapshot(BaseModel):
    ref: str
    kind: Literal["Deployment", "StatefulSet", "DaemonSet"]
    name: str
    namespace: str
    desired: int
    ready: int
    available: int
    updated: int
    labels: dict[str, str] = Field(default_factory=dict)
    selector: dict[str, str] = Field(default_factory=dict)
    pod_labels: dict[str, str] = Field(default_factory=dict)  # of its pod template
    asleep: bool = False  # KubeiQ holds it at zero for a sleep schedule
    claim_templates: list[str] = Field(default_factory=list)  # StatefulSets
    conditions: list[Condition] = Field(default_factory=list)
    # The object as the API returned it, for comparing specs (kubeiq/changes). Never serialized.
    raw: Any = Field(default=None, exclude=True, repr=False)


class ServiceSnapshot(BaseModel):
    ref: str
    name: str
    namespace: str
    type: str
    labels: dict[str, str] = Field(default_factory=dict)
    selector: dict[str, str] = Field(default_factory=dict)
    ports: list[str] = Field(default_factory=list)
    ready_endpoints: int = 0
    not_ready_endpoints: int = 0


class NodeSnapshot(BaseModel):
    ref: str
    name: str
    ready: bool
    unschedulable: bool = False
    pressure: list[str] = Field(default_factory=list)  # e.g. ["MemoryPressure"]
    taints: list[str] = Field(default_factory=list)
    allocatable: dict[str, str] = Field(default_factory=dict)
    created_at: datetime | None = None
    uid: str | None = None


class LogExcerpt(BaseModel):
    ref: str  # Pod ref + "/" + container
    pod: str
    container: str
    previous: bool
    lines: list[str] = Field(default_factory=list)
    truncated: bool = False
    error: str | None = None
    # Set when the lines were read from a log store and not from the node: "Loki 'prod'".
    origin: str | None = None


class ClaimSnapshot(BaseModel):
    ref: str
    name: str
    namespace: str
    phase: str
    storage_class: str | None = None
    size: str | None = None
    access_modes: list[str] = Field(default_factory=list)


class JobSnapshot(BaseModel):
    ref: str
    name: str
    namespace: str
    owner: str | None = None  # e.g. "CronJob/nightly-export"
    active: int = 0
    succeeded: int = 0
    failed: int = 0
    complete: bool = False
    failed_reason: str | None = None  # "BackoffLimitExceeded", "DeadlineExceeded"
    failed_message: str | None = None
    backoff_limit: int | None = None
    deadline_seconds: int | None = None


class CronJobSnapshot(BaseModel):
    ref: str
    name: str
    namespace: str
    schedule: str
    suspended: bool = False
    active: int = 0
    last_schedule: datetime | None = None
    last_success: datetime | None = None
    starting_deadline_seconds: int | None = None


class AutoscalerSnapshot(BaseModel):
    ref: str
    name: str
    namespace: str
    target: str  # ref of what it scales, e.g. "Deployment/shop/web"
    min_replicas: int = 1
    max_replicas: int
    current: int = 0
    desired: int = 0
    conditions: list[Condition] = Field(default_factory=list)


class IngressBackend(BaseModel):
    service: str
    port: str | None = None
    pointer: str  # JSON pointer to the service name in the Ingress spec
    host: str | None = None
    path: str | None = None


class IngressSnapshot(BaseModel):
    ref: str
    name: str
    namespace: str
    class_name: str | None = None
    backends: list[IngressBackend] = Field(default_factory=list)
    tls_secrets: list[str] = Field(default_factory=list)  # names only


class WebhookSnapshot(BaseModel):
    kind: Literal["validatingwebhookconfiguration", "mutatingwebhookconfiguration"]
    name: str
    webhooks: list[str] = Field(default_factory=list)  # names, in order
    policies: list[str] = Field(default_factory=list)  # failurePolicy per webhook


class CertificateSnapshot(BaseModel):
    """A cert-manager Certificate. The dates come from its status, never from the Secret."""

    ref: str
    name: str
    namespace: str
    ready: bool = True
    message: str | None = None
    not_after: datetime | None = None
    dns_names: list[str] = Field(default_factory=list)


class NearbyTag(BaseModel):
    """What a public registry has instead of a tag that does not exist (ADR 0030)."""

    image: str  # as the pod names it
    registry: str
    repository: str
    wanted: str
    read: int  # how many tags were looked at
    complete: bool  # False: the repository has more tags than KubeiQ reads
    exists: bool = False  # the tag is there after all
    tag: str | None = None  # the closest one, when any is close
    compatible: bool = False  # False: another major version


class MetricFact(BaseModel):
    """One thing a metrics source says about a pod or workload, with the query it came from
    (``metrics/evidence.py`` makes them, ``detectors/metrics.py`` reads them)."""

    kind: Literal["cpu_throttling", "memory_trend", "error_rate"]
    ref: str  # the pod or workload it is about
    container: str | None = None
    value: float  # throttling and error rate: a share from 0 to 1; trend: minutes of growth
    query: str
    details: dict[str, float | str] = Field(default_factory=dict)


class Gap(BaseModel):
    collector: str
    error: str


class EvidenceBundle(BaseModel):
    scope: Scope
    collected_at: datetime
    pods: list[PodSnapshot] = Field(default_factory=list)
    events: list[EventRecord] = Field(default_factory=list)
    workloads: list[WorkloadSnapshot] = Field(default_factory=list)
    services: list[ServiceSnapshot] = Field(default_factory=list)
    nodes: list[NodeSnapshot] = Field(default_factory=list)
    logs: list[LogExcerpt] = Field(default_factory=list)
    claims: list[ClaimSnapshot] = Field(default_factory=list)
    jobs: list[JobSnapshot] = Field(default_factory=list)
    cronjobs: list[CronJobSnapshot] = Field(default_factory=list)
    autoscalers: list[AutoscalerSnapshot] = Field(default_factory=list)
    ingresses: list[IngressSnapshot] = Field(default_factory=list)
    certificates: list[CertificateSnapshot] = Field(default_factory=list)
    webhooks: list[WebhookSnapshot] = Field(default_factory=list)
    # None: the classes could not be read, so nothing is concluded from their absence.
    storage_classes: list[str] | None = None
    default_storage_class: str | None = None
    nearby_tags: list[NearbyTag] = Field(default_factory=list)  # only when an admin allows it
    # What a Prometheus-compatible source says (ADR 0042). Empty when the cluster has none.
    metrics: list[MetricFact] = Field(default_factory=list)
    gaps: list[Gap] = Field(default_factory=list)

    @property
    def unhealthy_pods(self) -> list[PodSnapshot]:
        return [p for p in self.pods if p.unhealthy]


class ProgressEvent(BaseModel):
    step: str
    status: Literal["started", "completed", "failed"]
    detail: str | None = None
