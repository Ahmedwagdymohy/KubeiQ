"""What Cluster Cost never scales down, never calls waste and never resizes: KubeiQ itself and
its agent. Asleep or deleted, they could not wake or report anything again."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.clusters import home
from kubeiq.core.config import get_settings
from kubeiq.db.models import DEFAULT_ORG, AutofixRun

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


async def being_fixed(
    session: AsyncSession, cluster_id: str, namespace: str, workload: str | None = None
) -> bool:
    """Whether an automatic fix (ADR 0070) is at work on this workload (``Kind/namespace/name``),
    or on any of the namespace. It checks its own change: another one in the middle of that would
    make it put a good fix back. Ask after storing that you start (see ``autofix.engine``)."""
    query = select(AutofixRun.id).where(
        AutofixRun.org_id == DEFAULT_ORG,
        AutofixRun.cluster_id == cluster_id,
        AutofixRun.namespace == namespace,
        AutofixRun.status.in_(("running", "applied")),
    )
    if workload:
        query = query.where(AutofixRun.workload == workload)
    return await session.scalar(query.limit(1)) is not None
