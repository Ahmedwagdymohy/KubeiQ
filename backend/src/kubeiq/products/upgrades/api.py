"""Upgrade Advisor API. Upgrading is a matter of the whole cluster, so is reading this."""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from kubeiq.auth.deps import CurrentUser, check
from kubeiq.clusters.base import ClusterNotFoundError
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.registry import ClusterRegistry, get_registry
from kubeiq.products.upgrades import scan
from kubeiq.products.upgrades.models import UpgradeReport

router = APIRouter(prefix="/upgrades", tags=["upgrades"])
SCAN_TIMEOUT = 90


@router.get("", response_model=UpgradeReport)
async def upgrade_report(
    registry: Annotated[ClusterRegistry, Depends(get_registry)],
    user: CurrentUser,
    cluster_id: Annotated[str, Query(min_length=1, max_length=512)],
    target: Annotated[str | None, Query(pattern=r"^\d+\.\d+$", max_length=8)] = None,
) -> UpgradeReport:
    """What stands between this cluster and ``target`` (default: the next minor version)."""
    check(user, "read", cluster_id, None)
    try:
        api = registry.api_client(cluster_id)
        return await asyncio.wait_for(
            asyncio.to_thread(scan.scan, api, cluster_id, target), SCAN_TIMEOUT
        )
    except ClusterNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail="The cluster took too long to answer") from exc
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=describe_error(exc)) from exc
