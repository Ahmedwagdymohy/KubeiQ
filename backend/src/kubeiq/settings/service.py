"""Keep the cluster sources in sync with what is saved in Settings."""

import asyncio
from typing import Any

import yaml
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.clusters.gke import GkeProject
from kubeiq.clusters.registry import get_gke_source, get_token_source, get_uploaded_source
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


async def sync_gke(session: AsyncSession) -> None:
    """Load the saved GKE projects into the cluster registry (startup and after changes)."""
    get_gke_source().set_projects(await load_gke_projects(session))


async def refresh_gke_forever(interval: float = 300) -> None:
    """Find new or removed GKE clusters every few minutes, while projects are configured."""
    source = get_gke_source()
    while True:
        if source.projects:
            await asyncio.to_thread(source.discover)
        await asyncio.sleep(interval)


async def changes_enabled(session: AsyncSession) -> bool:
    """Cluster changes (scale, restart, delete, ...) are off until an admin turns them on."""
    value = await repository.get_value(session, repository.CHANGES_KEY)
    return bool(value and value.get("enabled"))
