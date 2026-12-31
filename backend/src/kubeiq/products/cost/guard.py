"""What Cluster Cost never scales down, never calls waste and never resizes: KubeiQ itself and
its agent. Asleep or deleted, they could not wake or report anything again."""

from typing import Any

from kubeiq.clusters import home
from kubeiq.core.config import get_settings

NAMESPACES = ("kubeiq", "kubeiq-agent")
_LABEL = "app.kubernetes.io/name"
APPS = ("kubeiq", "kubeiq-agent", "kubeiq-node-checks")


def namespaces() -> set[str]:
    # The namespace KubeiQ's own pod is in, as everything else knows it (clusters/home.py). By
    # name, on every cluster: Cluster Cost acts on its own, and does not stop to ask which
    # cluster it lives in.
    names = {*NAMESPACES, get_settings().node_checks_namespace, home.namespace() or ""}
    return names - {""}


def is_ours(namespace: str, obj: dict[str, Any] | None = None) -> bool:
    """Whether a namespace, or a workload in any namespace, belongs to KubeiQ."""
    if namespace in namespaces():
        return True
    if obj is None:
        return False
    labels = (obj.get("metadata") or {}).get("labels") or {}
    template = ((obj.get("spec") or {}).get("template") or {}).get("metadata") or {}
    return labels.get(_LABEL) in APPS or (template.get("labels") or {}).get(_LABEL) in APPS
