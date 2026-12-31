"""Fixes KubeiQ can make itself, as typed values instead of a command (ADR 0023).

A detector adds one to its finding when it knows exactly which field is wrong. It says which
field of which object, what the field held when it looked (``was``), and the new value, or
``None`` when only a person can know it. Nothing here comes from a model, and the names were
read from the cluster: ``kubeiq.fixes`` validates all of it again before using it.

What is not here stays a command to copy: anything about Secrets, RBAC, quotas, webhooks or
other cluster-wide objects, and anything that deletes or creates an object.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, Field

from kubeiq.collectors.models import ContainerSnapshot, PodSnapshot
from kubeiq.security.redaction import is_sensitive_name

TargetKind = Literal[
    "Deployment",
    "StatefulSet",
    "DaemonSet",
    "Service",
    "HorizontalPodAutoscaler",
    "Ingress",
]
WORKLOADS = ("Deployment", "StatefulSet", "DaemonSet")


class Target(BaseModel):
    kind: TargetKind
    namespace: str
    name: str


class InContainer(BaseModel):
    target: Target
    container: str
    init: bool = False


class SetImage(InContainer):
    type: Literal["image"] = "image"
    was: str
    image: str | None = None  # None: ask for a tag; the repository never changes
    # A tag a public registry has, filled in where the tag is asked for: a person confirms it.
    suggested: str | None = None


class SetEnv(InContainer):
    """The value is always asked for: KubeiQ only knows which name the app misses."""

    type: Literal["env"] = "env"
    name: str


class SetProbePort(InContainer):
    type: Literal["probe_port"] = "probe_port"
    probe: Literal["readiness", "liveness"]
    handler: Literal["httpGet", "tcpSocket"]
    was: int
    port: int
    # The probe's own port refused the connection: nothing listens there. Without that the port
    # may answer (a 404, a timeout) and only be undeclared, which is allowed: a person decides.
    refused: bool = False


class SetResource(BaseModel):
    type: Literal["resource"] = "resource"
    target: Target
    container: str | None = None  # None: every container that does not set it yet
    init: bool = False
    section: Literal["requests", "limits"]
    resource: Literal["cpu", "memory"]
    was: str | None = None
    value: str | None = None  # None: ask


class SetSelector(BaseModel):
    type: Literal["selector"] = "selector"
    target: Target
    key: str
    was: str
    value: str


class SetScaleTarget(BaseModel):
    type: Literal["scale_target"] = "scale_target"
    target: Target
    was: str
    value: str


class SetIngressBackend(BaseModel):
    type: Literal["ingress_backend"] = "ingress_backend"
    target: Target
    pointer: str  # where the Service name is, e.g. /spec/rules/0/http/paths/0/backend/service/name
    was: str
    value: str


Change = Annotated[
    SetImage
    | SetEnv
    | SetProbePort
    | SetResource
    | SetSelector
    | SetScaleTarget
    | SetIngressBackend,
    Field(discriminator="type"),
]


def workload_target(workload: str) -> Target | None:
    """``Deployment/shop/web`` as a target; None for a bare pod, a Job or a custom resource."""
    kind, _, rest = workload.partition("/")
    namespace, _, name = rest.partition("/")
    if kind not in WORKLOADS or not namespace or not name:
        return None
    return Target(kind=kind, namespace=namespace, name=name)


def missing_env(workload: str, c: ContainerSnapshot, name: str) -> SetEnv | None:
    """A name such as DB_PASSWORD belongs in a Secret, which KubeiQ never writes: no offer."""
    target = workload_target(workload)
    if target is None or is_sensitive_name(name):
        return None
    return SetEnv(target=target, container=c.name, init=c.init, name=name)


def image(
    workload: str, c: ContainerSnapshot, new: str | None, suggested: str | None = None
) -> SetImage | None:
    target = workload_target(workload)
    if target is None:
        return None
    return SetImage(
        target=target,
        container=c.name,
        init=c.init,
        was=c.image,
        image=new,
        suggested=suggested if new is None else None,
    )


def resource(
    workload: str,
    c: ContainerSnapshot,
    section: Literal["requests", "limits"],
    name: Literal["cpu", "memory"],
    value: str | None,
) -> SetResource | None:
    target = workload_target(workload)
    if target is None:
        return None
    was = (c.limits if section == "limits" else c.requests).get(name)
    return SetResource(
        target=target,
        container=c.name,
        init=c.init,
        section=section,
        resource=name,
        was=was,
        value=value,
    )


def container_named(pod: PodSnapshot, name: str) -> ContainerSnapshot | None:
    return next((c for c in pod.containers if c.name == name), None)
