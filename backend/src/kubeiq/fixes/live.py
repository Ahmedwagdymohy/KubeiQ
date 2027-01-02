"""The live object: reading it, showing it, who else manages it, and sending a patch."""

import json
from copy import deepcopy
from typing import Any

import yaml
from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from pydantic import BaseModel

from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.kube import FIX_MANAGER, request
from kubeiq.fixes.plan import Edit, read
from kubeiq.security.redaction import redact, redact_object

JSON_PATCH = "application/json-patch+json"
_LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"
# Set by the API server on every write: not part of what a person reviews.
_SERVER_FIELDS = ("managedFields", "resourceVersion", "generation", "uid", "creationTimestamp")
TYPED = "(the value you entered)"


def get(api: ApiClient, path: str, query: list[tuple[str, Any]] | None = None) -> dict[str, Any]:
    return dict(request(api, "GET", path, query=query))


def send(
    api: ApiClient, path: str, ops: list[dict[str, Any]], *, dry_run: bool = False
) -> dict[str, Any]:
    query: list[tuple[str, Any]] = [("fieldManager", FIX_MANAGER)]
    if dry_run:
        query.append(("dryRun", "All"))
    return dict(request(api, "PATCH", path, query=query, body=ops, content_type=JSON_PATCH))


def written_at(obj: dict[str, Any]) -> str | None:
    """When the cluster stored our change, by its own clock (pods are compared with it)."""
    times = [
        str(m["time"])
        for m in (obj.get("metadata") or {}).get("managedFields") or []
        if m.get("manager") == FIX_MANAGER and m.get("time")
    ]
    return max(times, default=None)


def tidy(obj: dict[str, Any]) -> dict[str, Any]:
    clean = deepcopy(obj)
    clean.pop("status", None)
    meta = clean.get("metadata") or {}
    for field in _SERVER_FIELDS:
        meta.pop(field, None)
    annotations = meta.get("annotations") or {}
    annotations.pop(_LAST_APPLIED, None)
    if not annotations:
        meta.pop("annotations", None)
    return clean


def show(obj: dict[str, Any], edits: list[Edit], typed: bool) -> str:
    """The object as YAML for the review: secrets masked, and the value someone just typed."""
    clean = tidy(obj)
    if typed:
        for edit in edits:
            item = read(clean, edit.at)
            if isinstance(item, dict) and "value" in item:
                item["value"] = TYPED
    text: str = yaml.safe_dump(redact_object(clean), sort_keys=False, allow_unicode=True, width=120)
    return text.strip()


class Owner(BaseModel):
    tool: str
    text: str


_HELM = "meta.helm.sh/release-name"
_ARGO = ("argocd.argoproj.io/tracking-id", "argocd.argoproj.io/instance")
_FLUX = ("kustomize.toolkit.fluxcd.io/name", "helm.toolkit.fluxcd.io/name")


def managed_by(obj: dict[str, Any]) -> list[Owner]:
    """Tools that hold the wanted state of this object and will undo or drift from a change."""
    meta = obj.get("metadata") or {}
    labels = meta.get("labels") or {}
    annotations = meta.get("annotations") or {}
    marks = {**labels, **annotations}
    managers = {str(m.get("manager", "")) for m in meta.get("managedFields") or []}
    found = []

    def named(keys: tuple[str, ...]) -> str:
        name = next((str(marks[k]) for k in keys if marks.get(k)), "")
        name = name.split(":", 1)[0][:63]  # an Argo CD tracking id is "app:group/Kind:ns/name"
        return f" ({name})" if name else ""

    if any(k in marks for k in _ARGO) or any(m.startswith("argocd") for m in managers):
        found.append(
            Owner(
                tool="Argo CD",
                text=f"Argo CD{named(_ARGO)} manages this object. With self-heal on it reverts "
                "this change, otherwise the app shows as out of sync. Make the change in Git too",
            )
        )
    flux = {"kustomize-controller", "helm-controller"} & managers
    if any(k in marks for k in _FLUX) or flux:
        found.append(
            Owner(
                tool="Flux",
                text=f"Flux{named(_FLUX)} manages this object and reverts this change the next "
                "time it reconciles. Make the change in Git too",
            )
        )
    if not found and (_HELM in marks or labels.get("app.kubernetes.io/managed-by") == "Helm"):
        found.append(
            Owner(
                tool="Helm",
                text=f"Helm{named((_HELM,))} installed this object. The next upgrade overwrites "
                "this change unless you make it in the chart's values too",
            )
        )
    controller = next((o for o in meta.get("ownerReferences") or [] if o.get("controller")), None)
    if controller:
        kind, name = str(controller.get("kind", ""))[:63], str(controller.get("name", ""))[:63]
        found.append(
            Owner(
                tool=kind,
                text=f"{kind} {name} owns this object and may change it back. "
                f"Make the change on {name} instead if it does",
            )
        )
    return found


def _message(exc: ApiException, secret: str | None) -> str:
    try:
        text = str(json.loads(exc.body or "{}").get("message") or "")
    except (ValueError, AttributeError):
        text = ""
    if secret:
        for quoted in (secret, json.dumps(secret)[1:-1]):
            text = text.replace(quoted, "***")
    text = " ".join(redact(text[:8192]).split())  # masking a very long text takes long
    return text if len(text) <= 300 else f"{text[:299].rstrip()}…"


class RefusalError(Exception):
    """The cluster said no. ``str()`` is safe to store; ``shown`` may quote the cluster."""

    def __init__(self, status: int, stored: str, shown: str | None = None) -> None:
        super().__init__(stored)
        self.status = status
        self.shown = shown or stored


CHANGED = "The object changed after your review, so nothing was applied. Review it again"


def refusal(exc: ApiException, secret: str | None = None) -> RefusalError:
    """What a 4xx answer means. ``secret``: a typed value the message may quote."""
    if exc.status == 409:
        return RefusalError(409, CHANGED)
    if exc.status == 404:
        return RefusalError(409, "The object no longer exists in the cluster")
    message = _message(exc, secret)
    webhook = "admission webhook" in message or "ValidatingAdmissionPolicy" in message
    if exc.status in (401, 403) and not webhook and "exceeded quota" not in message:
        hint = (
            ". Give KubeiQ's account the changes role in this cluster" if exc.status == 403 else ""
        )
        return RefusalError(502, describe_error(exc) + hint)
    who = "An admission policy in the cluster" if webhook else "The cluster"
    plain = f"{who} refused this change ({exc.status})"
    if not message:
        return RefusalError(422, plain)
    if secret is None:
        return RefusalError(422, f"{plain}: {message}")
    # The API server quotes what it refuses. The person who typed the value sees the message
    # without it; the activity log and the database get none of it.
    return RefusalError(422, plain, f"{plain}: {message}" if len(secret) >= 4 else plain)
