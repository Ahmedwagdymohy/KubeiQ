"""What an admin can allow KubeiQ to fix on its own, and what a run looks like (ADR 0070)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Kind = Literal["probe_port", "resource", "selector", "scale_target", "ingress_backend"]
Mode = Literal["auto", "approval"]
RunStatus = Literal[
    "pending",  # waits for a person to approve
    "running",  # being reviewed and applied
    "applied",  # applied; the rules are checking whether it worked
    "fixed",  # the rules say it worked: kept
    "reverted",  # it did not work, or nobody could tell: the previous values are back
    "stuck",  # it did not work and could not be put back: a person must look
    "refused",  # a guard said no before anything changed
    "rejected",  # a person said no
    "expired",  # nobody answered in time
    "gone",  # the problem was no longer there when KubeiQ looked again
    "retry",  # the object kept changing under the check: nothing changed, not counted as a try
]
OPEN: tuple[str, ...] = ("pending", "running", "applied")

# The kinds of change that may run without a click. Each is a typed change of ADR 0023 that a
# rule can know completely. A kind that is not here cannot be allowed, whatever is stored. Change
# this list and ADR 0070 together.
ALLOWED: dict[str, tuple[str, str]] = {
    "probe_port": (
        "Probe port",
        "A readiness or liveness probe checks a port the container does not listen on",
    ),
    "resource": (
        "Memory limit",
        "A container is killed at its memory limit. The limit is doubled, up to the ceiling below",
    ),
    "selector": ("Service selector", "A Service selects no pods because one label value is wrong"),
    "scale_target": ("Autoscaler target", "An autoscaler points at a workload that is not there"),
    "ingress_backend": (
        "Ingress backend",
        "An Ingress sends traffic to a Service that is not there",
    ),
}


class AutofixSettings(BaseModel):
    """The second switch (the first is cluster changes), the limits, and what paused itself."""

    enabled: bool = False
    per_cluster_per_hour: int = Field(default=3, ge=1, le=60)
    per_hour: int = Field(default=10, ge=1, le=200)
    approval_minutes: int = Field(default=60, ge=5, le=1440)
    # How far a memory limit may be raised: times the limit KubeiQ first found on the workload,
    # and never above this many Mi, however often the container is killed.
    memory_times: int = Field(default=4, ge=2, le=16)
    memory_max_mi: int = Field(default=8192, ge=256, le=1048576)
    # project id -> why KubeiQ stopped fixing there until an admin resumes it
    paused: dict[str, str] = Field(default_factory=dict)


class SettingsIn(BaseModel):
    enabled: bool
    per_cluster_per_hour: int = Field(default=3, ge=1, le=60)
    per_hour: int = Field(default=10, ge=1, le=200)
    approval_minutes: int = Field(default=60, ge=5, le=1440)
    memory_times: int = Field(default=4, ge=2, le=16)
    memory_max_mi: int = Field(default=8192, ge=256, le=1048576)


class KindOut(BaseModel):
    id: str
    name: str
    when: str


class PolicyIn(BaseModel):
    kind: Kind
    mode: Mode = "approval"
    production: bool = False


class PolicyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kind: str
    mode: Mode
    production: bool
    set_by: str
    set_at: datetime


class ProjectPolicies(BaseModel):
    project_id: str
    project: str
    paused: str | None = None  # why KubeiQ stopped here
    policies: list[PolicyOut]


class Counts(BaseModel):
    """The last 30 days, so a team can state its own revert rate."""

    fixed: int = 0
    reverted: int = 0
    stuck: int = 0
    refused: int = 0
    rejected: int = 0


class AutofixOut(BaseModel):
    enabled: bool
    allowed: bool  # False: KUBEIQ_AUTOFIX=false stops it whatever is saved
    changes_enabled: bool  # the first switch (ADR 0009)
    watch_enabled: bool  # Watch finds the problems; without it nothing starts
    per_cluster_per_hour: int
    per_hour: int
    approval_minutes: int
    memory_times: int
    memory_max_mi: int
    kinds: list[KindOut]
    projects: list[ProjectPolicies]
    counts: Counts


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    cluster_id: str
    namespace: str
    workload: str
    kind: str
    problem: str
    summary: str
    mode: Mode
    status: RunStatus
    detail: str | None
    investigation_id: str | None
    fix_id: str | None
    decided_by: str | None
    decided_at: datetime | None
    created_at: datetime
    finished_at: datetime | None
    expires_at: datetime | None = None  # pending: until when someone can answer
    confirm_name: str | None = None  # pending on production: the name the approver types
    can_decide: bool = False


class DecisionIn(BaseModel):
    """Yes or no, and on production the cluster's name. Never a change."""

    approve: bool
    confirm: str | None = Field(default=None, max_length=128)
