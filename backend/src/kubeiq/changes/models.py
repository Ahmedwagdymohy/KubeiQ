"""A change to a cluster object, as people see it."""

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

# What part of an object changed. Decides which kinds of incident a change can explain.
Part = Literal[
    "image",
    "env",
    "resources",
    "probe",
    "command",
    "config",
    "volumes",
    "labels",
    "account",
    "placement",
    "pull",
    "replicas",
    "restart",
    "node",
    "other",
]


class ChangeDetail(BaseModel):
    """One field: ``Image of app``, before and after. No values when they may be secret."""

    part: Part
    what: str
    action: Literal["changed", "added", "removed"] = "changed"
    before: str | None = None
    after: str | None = None
    hidden: bool = False  # the value changed, and may hold a secret


class ChangeSource(BaseModel):
    """Where a change came from, when a GitOps tool delivered it (ADR 0050), and the commit and
    pull request behind it when a Git connection can read the repository (ADR 0051)."""

    tool: str  # "Argo CD", "Flux"
    app: str  # the Application, Kustomization or HelmRelease
    app_kind: str
    app_namespace: str
    source_namespace: str | None = None  # Flux: where the app's source object lives
    repo: str | None = None
    path: str | None = None
    revision: str | None = None  # as the tool names it: a commit id or a chart version
    commit: str | None = None  # the full commit id, when the revision is one
    # True: the tool's own history says this revision was applied at that moment. False: it is
    # the revision the app holds now, and this is the object's latest change.
    exact: bool = False
    commit_title: str | None = None
    commit_author: str | None = None
    commit_url: str | None = None
    pull_number: int | None = None
    pull_title: str | None = None
    pull_url: str | None = None


class Change(BaseModel):
    kind: Literal["rollout", "restart", "config", "scale", "node"]
    ref: str  # the changed object, e.g. "ConfigMap/shop/web-config"
    namespace: str | None  # None: a cluster-wide object; only for who may read all of it
    at: datetime  # when it happened; with ``since``, the latest it can have happened
    since: datetime | None = None  # only known to be between ``since`` and ``at``
    title: str  # "The image went from 1.4.2 to 1.5.0"
    details: list[ChangeDetail] = Field(default_factory=list)
    by: str | None = None  # the KubeiQ user, when it went through KubeiQ
    via: str | None = None  # the tool that wrote it, e.g. "kubectl", "Helm"
    gap_seconds: int | None = None  # how long before the incident started
    # "Broke 4 minutes after the image went from 1.4.2 to 1.5.0". Only when the time, the
    # relation to the failing pods and a healthy state before all support it.
    headline: str | None = None
    relation: str | None = None  # why it is listed: "The failing pods run this version"
    rollback: list[str] = Field(default_factory=list)
    rollback_note: str | None = None
    source: ChangeSource | None = None
    # A GitOps tool manages the object and this change did not come from it: the next sync may
    # undo it, or the cluster now differs from Git.
    outside_git: bool = False


def problem(title: str) -> str:
    """What is wrong, from an incident's title, the same at every scan: "8 restarts" and
    "9 restarts" are one problem."""
    return re.sub(r"\d+", "#", title.rsplit(": ", 1)[-1][:64])
