"""Keep the cluster sources in sync with what is saved in Settings."""

import asyncio
from collections.abc import Callable
from typing import Any

import yaml
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.clusters.aks import AksScope
from kubeiq.clusters.eks import EksScope
from kubeiq.clusters.gke import GkeProject
from kubeiq.clusters.registry import (
    get_aks_source,
    get_eks_source,
    get_gke_source,
    get_token_source,
    get_uploaded_source,
)
from kubeiq.core.config import Settings
from kubeiq.settings import repository
from kubeiq.settings.crypto import decrypt


async def sync_uploaded_clusters(session: AsyncSession) -> None:
    """Load stored kubeconfigs into the cluster registry (startup and after changes)."""
    files = {
        row.name: yaml.safe_load(decrypt(row.content))
        for row in await repository.list_kubeconfigs(session)
    }
    get_uploaded_source().set_files(files)


async def load_token_clusters(session: AsyncSession) -> list[dict[str, Any]]:
    value = await repository.get_value(session, repository.TOKEN_KEY) or {}
    return list(value.get("clusters") or [])


async def save_token_clusters(session: AsyncSession, entries: list[dict[str, Any]]) -> None:
    await repository.put_value(session, repository.TOKEN_KEY, {"clusters": entries})
    get_token_source().set_entries(entries)


async def sync_token_clusters(session: AsyncSession) -> None:
    """Load token clusters into the cluster registry (startup and after changes)."""
    get_token_source().set_entries(await load_token_clusters(session))


async def load_gke_projects(session: AsyncSession) -> list[GkeProject]:
    value = await repository.get_value(session, repository.GKE_KEY) or {}
    return [GkeProject(**p) for p in value.get("projects") or []]


async def sync_clouds(session: AsyncSession) -> None:
    """Load what the admins chose in each cloud into the cluster registry, at startup."""
    get_gke_source().set_projects(await load_gke_projects(session))
    eks = await repository.get_value(session, repository.EKS_KEY) or {}
    get_eks_source().set_scopes([EksScope(**s) for s in eks.get("scopes") or []])
    aks = await repository.get_value(session, repository.AKS_KEY) or {}
    get_aks_source().set_scopes([AksScope(**s) for s in aks.get("scopes") or []])


async def refresh_clouds_forever(interval: float = 300) -> None:
    """Find new or removed clusters every few minutes, in the clouds an admin set up."""
    gke, eks, aks = get_gke_source(), get_eks_source(), get_aks_source()

    async def refresh(discover: Callable[[], None]) -> None:
        try:
            await asyncio.to_thread(discover)
        except Exception:  # one bad answer must not end the loop for every cloud
            logger.exception("Could not refresh the clusters of a cloud")

    while True:
        due = [gke.discover] if gke.projects else []
        due += [source.discover for source in (eks, aks) if source.scopes]
        await asyncio.gather(*(refresh(discover) for discover in due))
        await asyncio.sleep(interval)


async def changes_enabled(session: AsyncSession) -> bool:
    """Cluster changes (scale, restart, delete, ...) are off until an admin turns them on."""
    value = await repository.get_value(session, repository.CHANGES_KEY)
    return bool(value and value.get("enabled"))


async def sharing_enabled(session: AsyncSession) -> bool:
    """Public links to incident reports (ADR 0029): off until an admin turns them on."""
    value = await repository.get_value(session, repository.SHARING_KEY)
    return bool(value and value.get("enabled"))


async def registry_lookup(session: AsyncSession, base: Settings) -> bool:
    """Asking public registries for tags (ADR 0030): off unless an admin or the server's
    environment turns it on."""
    value = await repository.get_value(session, repository.REGISTRY_KEY)
    return base.registry_lookup if value is None else bool(value.get("enabled"))
