"""Compare pod templates field by field.

A template becomes a flat ``{path: [text, fingerprint]}``: the text is what may be shown
(redacted, short), the fingerprint is set when the text alone does not tell two values apart
(it was masked or cut). Status, resourceVersion and defaults the API server fills in never
take part.
"""

import json
from typing import Any

from kubeiq.changes.models import Change, ChangeDetail, Part
from kubeiq.detectors.commands import image_repository
from kubeiq.security.redaction import MASK, redact, redact_env_value
from kubeiq.settings.crypto import fingerprint

Flat = dict[str, list[str | None]]

MAX_TEXT = 120
MAX_DETAILS = 12
RESTARTED_AT = "kubectl.kubernetes.io/restartedAt"
# Written by controllers, not by whoever changed the workload.
_IGNORED_LABELS = {"pod-template-hash", "controller-revision-hash"}
_PROBES = {
    "livenessProbe": "Liveness probe",
    "readinessProbe": "Readiness probe",
    "startupProbe": "Startup probe",
}
_PLACEMENT = {
    "nodeSelector": "Node selector",
    "affinity": "Affinity",
    "tolerations": "Tolerations",
    "topologySpreadConstraints": "Topology spread",
    "priorityClassName": "Priority class",
    "nodeName": "Node name",
    "schedulerName": "Scheduler",
}
_POD_DONE = {"containers", "initContainers", "volumes", "serviceAccount", "ephemeralContainers"}


def _entry(raw: Any, text: str | None = None) -> list[str | None]:
    """``text`` is what may be shown of ``raw``; whatever it does not say is fingerprinted."""
    full = raw if isinstance(raw, str) else json.dumps(raw, sort_keys=True, default=str)
    if text is not None and len(text) > MAX_TEXT:
        text = f"{text[: MAX_TEXT - 1]}…"
    return [text, None if text == full else fingerprint(full)]


def flatten(template: dict[str, Any]) -> Flat:
    flat: Flat = {}
    meta, spec = template.get("metadata") or {}, template.get("spec") or {}
    for key, value in (meta.get("labels") or {}).items():
        if key not in _IGNORED_LABELS:
            flat[f"l/{key}"] = _entry(value, redact_env_value(key, value))
    for key, value in (meta.get("annotations") or {}).items():
        flat[f"a/{key}"] = _entry(value)
    for volume in spec.get("volumes") or []:
        flat[f"v/{volume.get('name')}"] = _entry(volume, _volume(volume))
    for key, value in spec.items():
        if key not in _POD_DONE:
            flat[f"p/{key}"] = _entry(value, value if isinstance(value, str) else None)
    for container in [*(spec.get("initContainers") or []), *(spec.get("containers") or [])]:
        _container(flat, container)
    return flat


def _container(flat: Flat, container: dict[str, Any]) -> None:
    at = f"c/{container.get('name')}"
    for key, value in container.items():
        if key == "name":
            continue
        if key == "env":
            for env in value or []:
                flat[f"{at}/env/{env.get('name')}"] = _env(env)
        elif key == "resources":
            for bound in ("requests", "limits"):
                for resource, amount in ((value or {}).get(bound) or {}).items():
                    flat[f"{at}/resources/{bound}.{resource}"] = _entry(str(amount), str(amount))
        elif key == "image":
            flat[f"{at}/image"] = [str(value), None]
        elif key in _PROBES:
            flat[f"{at}/{key}"] = _entry(value, _probe(value))
        elif key in {"command", "args"}:
            text = " ".join(str(part) for part in value or [])
            flat[f"{at}/{key}"] = _entry(text, redact(text))
        elif key == "envFrom":
            names = [n for source in value or [] if (n := _env_from(source))]
            flat[f"{at}/envFrom"] = _entry(value, ", ".join(names))
        else:
            flat[f"{at}/{key}"] = _entry(value, value if isinstance(value, str) else None)


def _env(env: dict[str, Any]) -> list[str | None]:
    source = env.get("valueFrom")
    if not source:
        value = env.get("value") or ""
        return _entry(value, redact_env_value(env.get("name") or "", value))
    for key, kind in (("secretKeyRef", "Secret"), ("configMapKeyRef", "ConfigMap")):
        if ref := source.get(key):
            return _entry(source, f"{kind} {ref.get('name')}, key {ref.get('key')}")
    if ref := source.get("fieldRef"):
        return _entry(source, f"field {ref.get('fieldPath')}")
    return _entry(source)


def _env_from(source: dict[str, Any]) -> str | None:
    for key, kind in (("secretRef", "Secret"), ("configMapRef", "ConfigMap")):
        if ref := source.get(key):
            return f"{kind} {ref.get('name')}"
    return None


def _volume(volume: dict[str, Any]) -> str | None:
    for key, kind, name in (
        ("configMap", "ConfigMap", "name"),
        ("secret", "Secret", "secretName"),
        ("persistentVolumeClaim", "claim", "claimName"),
    ):
        if source := volume.get(key):
            return f"{kind} {source.get(name)}"
    return None


def _probe(probe: dict[str, Any] | None) -> str | None:
    if http := (probe or {}).get("httpGet"):
        return f"HTTP {http.get('path') or '/'} on port {http.get('port')}"
    if tcp := (probe or {}).get("tcpSocket"):
        return f"TCP port {tcp.get('port')}"
    return None


def config_names(pod_spec: dict[str, Any]) -> dict[str, bool]:
    """ConfigMaps a pod reads: name -> True when mounted as files (a running pod sees an edit),
    False when read into the environment (only a started container does)."""
    found: dict[str, bool] = {}

    def add(name: str | None, mounted: bool) -> None:
        if name and name != "kube-root-ca.crt":
            found[name] = found.get(name, False) or mounted

    for volume in pod_spec.get("volumes") or []:
        add((volume.get("configMap") or {}).get("name"), True)
        for source in (volume.get("projected") or {}).get("sources") or []:
            add((source.get("configMap") or {}).get("name"), True)
    for container in [*(pod_spec.get("initContainers") or []), *(pod_spec.get("containers") or [])]:
        for source in container.get("envFrom") or []:
            add((source.get("configMapRef") or {}).get("name"), False)
        for env in container.get("env") or []:
            add(((env.get("valueFrom") or {}).get("configMapKeyRef") or {}).get("name"), False)
    return found


def _label(path: str) -> tuple[Part, str]:
    head, _, rest = path.partition("/")
    if head == "l":
        return "labels", f"Label {rest}"
    if head == "a":
        return ("restart", "Restart") if rest == RESTARTED_AT else ("other", f"Annotation {rest}")
    if head == "v":
        return "volumes", f"Volume {rest}"
    if head == "p":
        if rest in _PLACEMENT:
            return "placement", _PLACEMENT[rest]
        if rest == "serviceAccountName":
            return "account", "Service account"
        return ("pull", "Image pull secrets") if rest == "imagePullSecrets" else ("other", rest)
    container, _, field = rest.partition("/")
    group, _, name = field.partition("/")
    if group == "env":
        return "env", f"{name} in {container}"
    if group == "resources":
        bound, _, resource = name.partition(".")
        noun = "limit" if bound == "limits" else "request"
        shown = "CPU" if resource == "cpu" else resource.capitalize()
        return "resources", f"{shown} {noun} of {container}"
    if group in _PROBES:
        return "probe", f"{_PROBES[group]} of {container}"
    match group:
        case "image":
            return "image", f"Image of {container}"
        case "command" | "args":
            return "command", f"{group.capitalize()} of {container}"
        case "envFrom":
            return "env", f"Environment sources of {container}"
        case "volumeMounts":
            return "volumes", f"Volume mounts of {container}"
    return "other", f"{group} of {container}"


# Most telling first.
_ORDER: list[Part] = [
    "image",
    "command",
    "env",
    "config",
    "resources",
    "probe",
    "volumes",
    "account",
]


def diff(before: Flat, after: Flat, limit: int | None = MAX_DETAILS) -> list[ChangeDetail]:
    """What differs, the most telling first. A new or removed container is one line."""
    containers = [{p.split("/")[1] for p in flat if p[:2] == "c/"} for flat in (before, after)]
    details = [
        ChangeDetail(part="other", what=f"Container {name}", action=action)
        for name, action in (
            *((n, "added") for n in sorted(containers[1] - containers[0])),
            *((n, "removed") for n in sorted(containers[0] - containers[1])),
        )
    ]
    both = containers[0] & containers[1]
    for path in sorted(before.keys() | after.keys()):
        if path[:2] == "c/" and path.split("/")[1] not in both:
            continue
        old, new = before.get(path), after.get(path)
        if old == new:
            continue
        part, what = _label(path)
        detail = ChangeDetail(part=part, what=what)
        if old is None or new is None:
            detail.action = "added" if old is None else "removed"
        detail.before, detail.after = old[0] if old else None, new[0] if new else None
        shown = [v for v in (detail.before, detail.after) if v]
        # Saying "[REDACTED] to [REDACTED]" helps nobody: say that it changed.
        if any(MASK in v for v in shown) or (old and new and old[0] == new[0]):
            detail.hidden = any(MASK in v for v in shown)
            detail.before = detail.after = None
        details.append(detail)
    details.sort(key=lambda d: _ORDER.index(d.part) if d.part in _ORDER else len(_ORDER))
    return details[:limit]


def tag_of(image: str) -> str:
    return image[len(image_repository(image)) :].lstrip(":@")


def _short(value: str | None) -> bool:
    return bool(value) and len(value or "") <= 40


def clause(change: Change) -> str:
    """The change as part of a sentence: "the image went from 1.4.2 to 1.5.0"."""
    name = change.ref.split("/")[-1]
    details = change.details
    first = details[0] if details else None
    if change.kind == "config":
        if first and first.action == "removed" and first.what == "ConfigMap":
            return f"ConfigMap {name} was deleted"
        keys = [d.what.removeprefix("Key ") for d in details]
        if len(keys) == 1 and first:
            verb = "changed" if first.action == "changed" else f"was {first.action}"
            return f"key {keys[0]} in ConfigMap {name} {verb}"
        if keys:
            return f"{len(keys)} keys in ConfigMap {name} changed"
        return f"ConfigMap {name} was edited"
    if change.kind == "restart":
        return f"{name} was restarted"
    if change.kind == "scale" and first:
        span = f"from {first.before} to {first.after}" if first.before else f"to {first.after}"
        return f"{name} was scaled {span} replicas"
    if change.kind == "node" and first:
        return f"node {name} {first.what}"
    if first is None:
        return f"{name} changed"
    if first.part == "image" and first.before and first.after:
        old, new = first.before, first.after
        if image_repository(old) == image_repository(new) and tag_of(old) and tag_of(new):
            old, new = tag_of(old), tag_of(new)
        return f"the image went from {old} to {new}"
    if first.action == "changed" and _short(first.before) and _short(first.after):
        return f"{_the(first)} went from {first.before} to {first.after}"
    return f"{_the(first)} was {first.action}"


def _the(detail: ChangeDetail) -> str:
    """ "Memory limit of app" -> "the memory limit of app"; a variable keeps its bare name."""
    if detail.part == "env" and " in " in detail.what:
        return detail.what
    word = detail.what.split(" ", 1)[0]
    return f"the {detail.what[0].lower() if word.istitle() else detail.what[0]}{detail.what[1:]}"


def title(change: Change) -> str:
    text = clause(change)
    more = len(change.details) - 1
    if change.kind == "rollout" and more > 0:
        text += f", and {more} more field{'' if more == 1 else 's'} changed"
    return text[0].upper() + text[1:] if text.startswith(("the ", "node ", "key ")) else text
