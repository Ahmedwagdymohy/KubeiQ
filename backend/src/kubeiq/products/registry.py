"""Every product and what it brings: routes, MCP tools, background work (ADR 0006, 0037).

Only this file and ``main.py`` import products. A product that is off is simply not used here, so
its routes do not exist and its work never starts.
"""

from collections.abc import Awaitable, Callable, Coroutine, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.clusters.registry import get_registry
from kubeiq.core.config import Settings
from kubeiq.core.products import Forget, Held, ProductId, Release
from kubeiq.mcp.tools import Tool
from kubeiq.products.cost import api as cost_api
from kubeiq.products.cost import apply as cost_apply
from kubeiq.products.cost import hold as cost_hold
from kubeiq.products.cost import service as cost
from kubeiq.products.cost import sleep as cost_sleep
from kubeiq.products.doctor import (
    diagnose,
    evidence,
    fixes,
    investigations,
    proposals,
    shares,
)
from kubeiq.products.doctor import mcp_tools as doctor_tools
from kubeiq.products.manager import api as manager
from kubeiq.products.manager import mcp_tools as manager_tools
from kubeiq.products.manager import terminal
from kubeiq.products.map import api as map_api
from kubeiq.products.security import api as security_api
from kubeiq.products.security import mcp_tools as security_tools
from kubeiq.products.security import schedule
from kubeiq.products.security import service as security
from kubeiq.products.upgrades import api as upgrade_api


def _nothing(_: Settings) -> list[Coroutine[Any, Any, None]]:
    return []


@dataclass(frozen=True)
class Product:
    id: ProductId
    name: str
    routers: Sequence[APIRouter]  # for signed-in users
    open_routers: Sequence[APIRouter] = ()  # check who is asking themselves
    tools: Sequence[Tool] = ()  # for MCP clients
    # Once at every start, when the database is ready.
    prepare: Callable[[AsyncSession], Awaitable[object]] | None = None
    # Loops that run beside the app until it stops.
    background: Callable[[Settings], list[Coroutine[Any, Any, None]]] = _nothing
    shutdown: Callable[[], Awaitable[None]] | None = None
    # Also asked while the product is off: its data of a removed cluster goes either way.
    forget_clusters: Forget | None = None
    # What it changed in clusters and means to change back, and how to give that back before
    # KubeiQ stops making changes (the switch goes off, a cluster is removed). Asked while off too.
    held: Held | None = None
    release: Release | None = None
    # Once at every start while the product is off: what it left behind is said, not forgotten.
    when_off: Callable[[AsyncSession], Awaitable[object]] | None = None


def _security_loops(settings: Settings) -> list[Coroutine[Any, Any, None]]:
    return [schedule.run_forever(get_registry())] if settings.security_schedule else []


def _cost_loops(settings: Settings) -> list[Coroutine[Any, Any, None]]:
    seconds = settings.cost_sample_seconds
    sampling = [cost.sample_forever(get_registry(), seconds)] if seconds > 0 else []
    return [
        *sampling,
        cost_apply.watch_forever(get_registry()),
        cost_sleep.run_forever(get_registry()),
    ]


PRODUCTS: tuple[Product, ...] = (
    Product(
        id="doctor",
        name="Cluster Doctor",
        routers=(
            evidence.router,
            diagnose.router,
            investigations.router,
            fixes.router,
            shares.router,
            proposals.router,
        ),
        tools=doctor_tools.TOOLS,
    ),
    Product(id="map", name="Cluster Map", routers=(map_api.router,)),
    Product(
        id="manager",
        name="Cluster Manager",
        routers=(manager.router,),
        open_routers=(terminal.router,),  # a WebSocket: the session cookie and the page's origin
        tools=manager_tools.TOOLS,
    ),
    Product(
        id="security",
        name="Cluster Security",
        routers=(security_api.router,),
        tools=security_tools.TOOLS,
        prepare=security.sweep,
        background=_security_loops,
        shutdown=security.shutdown,
        forget_clusters=security.forget_clusters,
    ),
    Product(
        id="cost",
        name="Cluster Cost",
        routers=(cost_api.router,),
        background=_cost_loops,
        forget_clusters=cost.forget_clusters,
        held=cost_hold.held,
        release=cost_hold.release,
        when_off=cost_hold.warn_when_off,
    ),
    Product(id="upgrades", name="Upgrade Advisor", routers=(upgrade_api.router,)),
)


def select(ids: Iterable[ProductId]) -> list[Product]:
    wanted = set(ids)
    return [p for p in PRODUCTS if p.id in wanted]
