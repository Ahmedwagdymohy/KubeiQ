"""The one gate every change to a cluster passes (ADR 0009), whichever part of KubeiQ asks."""

from typing import Any

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository as audit
from kubeiq.auth.access import Permission
from kubeiq.auth.deps import Principal, check
from kubeiq.clusters import home, meta
from kubeiq.clusters.base import ClusterNotFoundError
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.core.config import get_settings
from kubeiq.settings.service import changes_enabled


async def production_name(
    session: AsyncSession, registry: ClusterRegistry, cluster_id: str
) -> str | None:
    """The name to type before a change on this cluster; None when it is not production."""
    settings = await meta.get(session, cluster_id)
    if not settings.production:
        return None
    try:
        return settings.display_name or registry.get_cluster(cluster_id).name
    except ClusterNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


async def allow_change(
    session: AsyncSession,
    registry: ClusterRegistry,
    user: Principal,
    cluster_id: str,
    namespace: str | None,
    confirm: str | None,
    action: str = "k8s.change",
    target: str | None = None,
    *,
    permission: Permission,
    ask_name: bool = True,
    applied: dict[str, Any] | None = None,
) -> None:
    """ADR 0009: changes are on, the user has ``permission`` here, and production names are typed.
    No role skips any of it (ADR 0036).

    A refused attempt is recorded before the refusal is raised: "every attempt" includes the
    ones that were not allowed. ``ask_name=False`` is for a review that changes nothing and is
    followed by a confirmed call. ``applied`` is the object being written, when the caller
    sends one whole: on the cluster KubeiQ runs in, it may not ask for access to a node.
    """
    try:
        if not await changes_enabled(session):
            raise HTTPException(
                status_code=403,
                detail="Cluster changes are turned off. An admin can turn them on in Settings",
            )
        check(user, permission, cluster_id, namespace)
        # KubeiQ's own namespace holds its keys: no role changes or opens it (clusters/home.py).
        if home.names_home(target) or await home.is_home(registry, cluster_id, namespace):
            raise HTTPException(status_code=403, detail=home.REFUSAL)
        reach = None if applied is None else home.host_reach(applied)
        if (
            reach
            and not get_settings().allow_host_pods_on_home_cluster
            and await home.runs_here(registry, cluster_id)
        ):
            raise HTTPException(status_code=403, detail=home.HOST_REFUSAL.format(what=reach))
        name = await production_name(session, registry, cluster_id) if ask_name else None
        if name and (confirm or "").strip() != name:
            raise HTTPException(
                status_code=422,
                detail=f"{name} is a production cluster. Type its name to confirm this change",
            )
    except HTTPException as exc:
        await audit.record(
            session,
            user.username,
            action,
            target=target,
            cluster_id=cluster_id,
            namespace=namespace,
            detail=f"Refused: {exc.detail}",
            ok=False,
        )
        raise
