"""Versioned API router. Feature routers are included here.

Everything except sign-in and connect.sh needs a signed-in user: a session cookie,
``Bearer <master key>`` or ``Bearer <personal API token>`` (reads only, ADR 0018).
connect.sh hands over a kubeconfig with a one-time code (ADR 0014). Other tools deliver alerts
with their source's own secret, which opens nothing else (ADR 0024). A public link's token opens one
stored copy of a report (ADR 0029).
"""

from fastapi import APIRouter, Depends

from kubeiq.api.v1 import (
    ai,
    alerts,
    auth,
    clusters,
    connect,
    diagnose,
    evidence,
    fixes,
    fleet,
    investigations,
    mcp,
    me,
    memory,
    projects,
    registries,
    settings,
    shares,
    tokens,
    two_factor,
    users,
    watch,
)
from kubeiq.auth.deps import current_principal
from kubeiq.products.insights import api as insights_api
from kubeiq.products.manager import api as manager_api
from kubeiq.products.manager import terminal
from kubeiq.products.map import api as map_api
from kubeiq.products.security import api as security_api

router = APIRouter(prefix="/api/v1")
router.include_router(auth.router)
# connect.sh and the kubeconfig it hands over: authorized by a one-time code, not a session.
router.include_router(connect.public)
# Alerts from Alertmanager, PagerDuty and Opsgenie: authorized by the alert source's secret.
router.include_router(alerts.public)
# The copy behind a public link to a report: authorized by the link's own token (ADR 0029).
router.include_router(shares.public)
# The terminal is a WebSocket: it checks the session cookie and the page's origin itself.
router.include_router(terminal.router)

protected = APIRouter(dependencies=[Depends(current_principal)])
protected.include_router(clusters.router)
protected.include_router(ai.router)
protected.include_router(me.router)
protected.include_router(tokens.router)
protected.include_router(two_factor.router)
protected.include_router(mcp.router)
protected.include_router(connect.admin)
protected.include_router(evidence.router)
protected.include_router(fleet.router)
protected.include_router(diagnose.router)
protected.include_router(investigations.router)
protected.include_router(fixes.router)
protected.include_router(shares.router)
protected.include_router(settings.router)
protected.include_router(registries.router)
protected.include_router(users.router)
protected.include_router(projects.router)
protected.include_router(watch.router)
protected.include_router(alerts.router)
protected.include_router(alerts.admin)
protected.include_router(memory.router)
protected.include_router(map_api.router)
protected.include_router(manager_api.router)
protected.include_router(insights_api.router)
protected.include_router(security_api.router)
router.include_router(protected)
