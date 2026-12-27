"""From a typed change and the live object to the exact edits, and from edits to a JSON patch.

Everything here is a pure function. Names and values in a change were read from the cluster, so
each one is validated again and compared with the live object: a fix is only planned while the
field still holds what the detector saw.
"""

import re
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from kubernetes.utils.quantity import parse_quantity
from pydantic import BaseModel

from kubeiq.clusters.kube import resource_path
from kubeiq.detectors.changes import (
    WORKLOADS,
    Change,
    SetEnv,
    SetImage,
    SetIngressBackend,
    SetProbePort,
    SetResource,
    SetScaleTarget,
    SetSelector,
    Target,
)
from kubeiq.detectors.commands import image_repository

# The only objects a fix can touch: a fixed path per kind, never one worked out from input.
PATHS: dict[str, tuple[str, str, str]] = {
    "Deployment": ("apps", "v1", "deployments"),
    "StatefulSet": ("apps", "v1", "statefulsets"),
    "DaemonSet": ("apps", "v1", "daemonsets"),
    "Service": ("", "v1", "services"),
    "HorizontalPodAutoscaler": ("autoscaling", "v2", "horizontalpodautoscalers"),
    "Ingress": ("networking.k8s.io", "v1", "ingresses"),
}
MAX_VALUE = 4096
_NAMED = "name="  # a path step that picks a list item by its name: "name=web"
_DNS_NAME = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")
_IMAGE = re.compile(
    r"[a-z0-9][a-z0-9._-]*(?::[0-9]{1,5})?(?:/[a-z0-9][a-z0-9._-]*)*"
    r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?(?:@sha256:[a-f0-9]{64})?"
)
_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,254}")
_QUANTITY = re.compile(r"[0-9]{1,9}(?:\.[0-9]{1,3})?(?:m|[KMGT]i?|k)?")
_LABEL_KEY = re.compile(r"(?:[a-z0-9][a-z0-9.-]{0,252}/)?[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
_LABEL_VALUE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,61}[A-Za-z0-9])?")
_BACKEND = re.compile(
    r"/spec/(?:rules/[0-9]{1,4}/http/paths/[0-9]{1,4}/backend|defaultBackend)/service/name"
)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class PlanError(Exception):
    """This fix cannot be planned. ``stale``: the object is not what the diagnosis saw."""

    def __init__(self, message: str, stale: bool = False) -> None:
        super().__init__(message)
        self.stale = stale


class Ask(BaseModel):
    """A value only a person knows, asked for before the review."""

    label: str
    hint: str
    secret: bool = False  # it may hold a credential: hidden while typing, never logged
    value: str | None = None  # filled in to begin with; the person still has to send it


class Edit(BaseModel):
    """One field: what it holds now and what it will hold. ``None``: the field is not there."""

    at: list[str]
    before: Any = None
    after: Any = None


@dataclass(frozen=True)
class Plan:
    edits: list[Edit]
    summary: str  # shown, and written to the activity log: never holds a typed value


def path_of(target: Target) -> str:
    group, version, resource = PATHS[target.kind]
    return resource_path(group, version, resource, target.namespace, target.name)


def audit_target(target: Target) -> str:
    return f"{PATHS[target.kind][2]}/{target.name}"


def ask(change: Change) -> Ask | None:
    if isinstance(change, SetEnv):
        return Ask(
            label=f"Value for {change.name}",
            hint=(
                "Stored as plain text in the workload, where anyone who can read it sees it. "
                "For a password, use a Secret instead"
            ),
            secret=True,
        )
    if isinstance(change, SetImage) and change.image is None:
        repository = image_repository(change.was)
        hint = f"A tag of {repository} that exists in the registry"
        suggested = change.suggested
        if suggested is None or not _TAG.fullmatch(suggested):
            return Ask(label="Tag", hint=hint)
        return Ask(
            label="Tag",
            hint=(
                f"{suggested} exists in the registry and is the closest to the missing one. It is "
                "a suggestion: check that it is the version you want"
            ),
            value=suggested,
        )
    if isinstance(change, SetResource) and change.value is None:
        example = "250m" if change.resource == "cpu" else "256Mi"
        return Ask(
            label=f"New {change.resource} {change.section.removesuffix('s')}",
            hint=f"For example {example}. Now {change.was or 'not set'}",
        )
    return None


def plan(change: Change, live: dict[str, Any], value: str | None) -> Plan:
    """The edits that make ``change`` on the live object. ``value`` answers ``ask``."""
    asked = ask(change)
    if asked is None and value is not None:
        raise PlanError("This fix does not take a value")
    if asked is not None and not (value or "").strip():
        raise PlanError(f"Enter a value: {asked.label}")
    if isinstance(change, SetImage):
        return _image(change, live, value)
    if isinstance(change, SetEnv):
        return _env(change, live, value or "")
    if isinstance(change, SetProbePort):
        return _probe(change, live)
    if isinstance(change, SetResource):
        return _resource(change, live, value)
    if isinstance(change, SetSelector):
        return _selector(change, live)
    if isinstance(change, SetScaleTarget):
        return _scale_target(change, live)
    return _backend(change, live)


def _need(pattern: re.Pattern[str], value: str, what: str) -> str:
    if not pattern.fullmatch(value):
        raise PlanError(f"This is not a valid {what}")
    return value


def _expect(live: dict[str, Any], at: list[str], was: Any) -> Any:
    now = read(live, at)
    if not same(now, was):
        raise PlanError(
            "This was changed after the diagnosis. Investigate again to get a current fix",
            stale=True,
        )
    return now


def _containers(target: Target, live: dict[str, Any], init: bool) -> tuple[list[str], list[Any]]:
    if target.kind not in WORKLOADS:
        raise PlanError("Only a workload has containers")
    at = ["spec", "template", "spec", "initContainers" if init else "containers"]
    return at, read(live, at) or []


def _container(target: Target, live: dict[str, Any], name: str, init: bool) -> list[str]:
    at, items = _containers(target, live, init)
    if sum(c.get("name") == name for c in items) != 1:
        raise PlanError(
            "The container of this diagnosis is no longer there. Investigate again", stale=True
        )
    return [*at, _NAMED + name]


def _image(change: SetImage, live: dict[str, Any], value: str | None) -> Plan:
    at = [*_container(change.target, live, change.container, change.init), "image"]
    now = _expect(live, at, change.was)
    repository = image_repository(change.was)
    new = change.image or f"{repository}:{_need(_TAG, (value or '').strip(), 'image tag')}"
    _need(_IMAGE, new, "image name")
    # The rules only ever correct a tag. Another repository would be another program.
    if image_repository(new) != repository:
        raise PlanError("A fix never changes the image's repository")
    if new == now:
        raise PlanError("That is the image it already uses")
    return Plan(
        [Edit(at=at, before=now, after=new)],
        f"Set the image of container {change.container} from {now} to {new}",
    )


def _env(change: SetEnv, live: dict[str, Any], value: str) -> Plan:
    _need(_ENV_NAME, change.name, "variable name")
    if len(value) > MAX_VALUE:
        raise PlanError(f"The value is longer than {MAX_VALUE} characters")
    if _CONTROL.search(value):
        raise PlanError("The value must be one line of text")
    if re.fullmatch(r"<[^<>]*>", value.strip()):
        raise PlanError("Replace the placeholder with the real value")
    container = _container(change.target, live, change.container, change.init)
    at = [*container, "env", _NAMED + change.name]
    _expect(live, at, None)
    return Plan(
        [Edit(at=at, after={"name": change.name, "value": value})],
        f"Set {change.name} on container {change.container}",
    )


def _probe(change: SetProbePort, live: dict[str, Any]) -> Plan:
    container = _container(change.target, live, change.container, False)
    at = [*container, f"{change.probe}Probe", change.handler, "port"]
    now = _expect(live, at, change.was)
    if not 1 <= change.port <= 65535:
        raise PlanError("This is not a valid port")
    return Plan(
        [Edit(at=at, before=now, after=change.port)],
        f"Point the {change.probe} probe of container {change.container} at port {change.port} "
        f"instead of {now}",
    )


def _resource(change: SetResource, live: dict[str, Any], value: str | None) -> Plan:
    new = _need(_QUANTITY, change.value or (value or "").strip(), "quantity, such as 250m or 256Mi")
    if not (_quantity(new) or 0) > 0:
        raise PlanError("The value must be an amount above zero, such as 250m or 256Mi")
    field = ["resources", change.section, change.resource]
    what = f"{change.resource} {change.section.removesuffix('s')}"
    if change.container is not None:
        at = [*_container(change.target, live, change.container, change.init), *field]
        now = _expect(live, at, change.was)
        if now is not None and same(now, new, quantity=True):
            raise PlanError("That is the value it already has")
        return Plan(
            [Edit(at=at, before=now, after=new)],
            f"Set the {what} of container {change.container} to {new} (now {now or 'not set'})",
        )
    at, items = _containers(change.target, live, False)
    paths = [[*at, _NAMED + str(c.get("name")), *field] for c in items]
    edits = [Edit(at=p, after=new) for p in paths if read(live, p) is None]
    if not edits:
        raise PlanError(
            f"Every container has a {what} now. Investigate again to see what is left", stale=True
        )
    names = ", ".join(e.at[len(at)].removeprefix(_NAMED) for e in edits)
    return Plan(edits, f"Set the {what} of container {names} to {new}")


def _selector(change: SetSelector, live: dict[str, Any]) -> Plan:
    at = ["spec", "selector", _need(_LABEL_KEY, change.key, "label")]
    now = _expect(live, at, change.was)
    new = _need(_LABEL_VALUE, change.value, "label value")
    return Plan(
        [Edit(at=at, before=now, after=new)],
        f"Change the selector from {change.key}={now} to {change.key}={new}",
    )


def _scale_target(change: SetScaleTarget, live: dict[str, Any]) -> Plan:
    at = ["spec", "scaleTargetRef", "name"]
    now = _expect(live, at, change.was)
    new = _need(_DNS_NAME, change.value, "name")
    return Plan([Edit(at=at, before=now, after=new)], f"Scale {new} instead of {now}")


def _backend(change: SetIngressBackend, live: dict[str, Any]) -> Plan:
    at = _need(_BACKEND, change.pointer, "Ingress route").strip("/").split("/")
    now = _expect(live, at, change.was)
    new = _need(_DNS_NAME, change.value, "Service name")
    return Plan([Edit(at=at, before=now, after=new)], f"Route to Service {new} instead of {now}")


# Reading and patching fields.


def _find(node: Any, step: str) -> Any:
    """The list index or dict key ``step`` means in ``node``; None when it is not there."""
    if isinstance(node, list):
        if step.startswith(_NAMED):
            name = step.removeprefix(_NAMED)
            found = [i for i, x in enumerate(node) if isinstance(x, dict) and x.get("name") == name]
            if len(found) > 1:
                raise PlanError(f"{name} is set more than once. Correct it by hand")
            return found[0] if found else None
        return int(step) if step.isdigit() and int(step) < len(node) else None
    return step if isinstance(node, dict) and step in node else None


def read(obj: dict[str, Any], at: list[str]) -> Any:
    node: Any = obj
    for step in at:
        key = _find(node, step)
        if key is None:
            return None
        node = node[key]
    return node


def _quantity(value: Any) -> Decimal | None:
    try:
        return Decimal(parse_quantity(value))
    except (ValueError, TypeError, ArithmeticError):
        return None


def same(a: Any, b: Any, quantity: bool = False) -> bool:
    """Equal, or the same amount written another way (``1000m`` and ``1``)."""
    if a == b:
        return True
    if not quantity or a is None or b is None:
        return False
    left, right = _quantity(a), _quantity(b)
    return left is not None and left == right


def holds(obj: dict[str, Any], edits: list[Edit], when: str) -> bool:
    """Whether every edited field holds its ``before`` or ``after`` value in ``obj``."""
    try:
        return all(
            same(read(obj, e.at), getattr(e, when), quantity="resources" in e.at) for e in edits
        )
    except PlanError:
        return False


def _nest(steps: list[str], value: Any) -> Any:
    for step in reversed(steps):
        value = [value] if step.startswith(_NAMED) else {step: value}
    return value


def _escape(step: str) -> str:
    return step.replace("~", "~0").replace("/", "~1")


def patch(live: dict[str, Any], edits: list[Edit]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """A JSON patch that writes each edit's ``after``, and the object it should result in.

    The first two operations bind it to the object that was read: the API server answers 409
    when the object has another version by the time the patch arrives.
    """
    meta = live["metadata"]
    ops: list[dict[str, Any]] = [
        {"op": "replace", "path": "/metadata/uid", "value": meta["uid"]},
        {"op": "replace", "path": "/metadata/resourceVersion", "value": meta["resourceVersion"]},
    ]
    obj = deepcopy(live)
    for edit in edits:
        op = write(obj, edit)
        if op:
            ops.append(op)
    return ops, obj


def write(obj: dict[str, Any], edit: Edit) -> dict[str, Any] | None:
    """Write the edit into ``obj`` and return it as one JSON patch operation."""
    node: Any = obj
    pointer = ""
    for i, step in enumerate(edit.at):
        key = _find(node, step)
        last = i == len(edit.at) - 1
        if key is None:
            if edit.after is None:
                return None  # already gone
            value = deepcopy(_nest(edit.at[i + 1 :], edit.after))
            if isinstance(node, list):
                if not (step.startswith(_NAMED) and last):
                    raise PlanError("The field of this fix is no longer there", stale=True)
                node.append(value)
                return {"op": "add", "path": f"{pointer}/-", "value": value}
            node[step] = value
            return {"op": "add", "path": f"{pointer}/{_escape(step)}", "value": value}
        pointer += f"/{_escape(str(key))}"
        if last:
            if edit.after is None:
                del node[key]
                return {"op": "remove", "path": pointer}
            node[key] = deepcopy(edit.after)
            return {"op": "replace", "path": pointer, "value": deepcopy(edit.after)}
        node = node[key]
    return None
