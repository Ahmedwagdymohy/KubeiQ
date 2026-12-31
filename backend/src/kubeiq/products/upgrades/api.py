"""Upgrade Advisor API. Upgrading is a matter of the whole cluster, so is reading this."""

import asyncio
import time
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
# A check lists a lot of the cluster. Its answer is kept for a minute and a cluster is checked
# by one request at a time, so reloading the page, or a loop, costs the cluster one check.
KEEP_SECONDS = 60
MAX_KEPT = 128
_kept: dict[tuple[str, str | None], tuple[float, UpgradeReport]] = {}
_busy: dict[str, asyncio.Lock] = {}


def forget() -> None:
    _kept.clear()
    _busy.clear()


def _recent(key: tuple[str, str | None]) -> UpgradeReport | None:
    held = _kept.get(key)
    return held[1] if held and time.monotonic() - held[0] < KEEP_SECONDS else None


@router.get("", response_model=UpgradeReport)
async def upgrade_report(
    registry: Annotated[ClusterRegistry, Depends(get_registry)],
    user: CurrentUser,
    cluster_id: Annotated[str, Query(min_length=1, max_length=512)],
    target: Annotated[str | None, Query(pattern=r"^\d+\.\d+$", max_length=8)] = None,
) -> UpgradeReport:
    """What stands between this cluster and ``target`` (default: the next minor version)."""
    check(user, "read", cluster_id, None)
    key = (cluster_id, target)
    try:
        api = registry.api_client(cluster_id)
        if len(_busy) > MAX_KEPT and not any(lock.locked() for lock in _busy.values()):
            _busy.clear()
        async with _busy.setdefault(cluster_id, asyncio.Lock()):
            if (report := _recent(key)) is not None:
                return report
            report = await asyncio.wait_for(
                asyncio.to_thread(scan.scan, api, cluster_id, target), SCAN_TIMEOUT
            )
            if len(_kept) >= MAX_KEPT:
                _kept.clear()
            _kept[key] = (time.monotonic(), report)
            return report
    except ClusterNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail="The cluster took too long to answer") from exc
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=describe_error(exc)) from exc
