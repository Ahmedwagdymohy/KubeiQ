"""Versioned API router. The platform's routers are included here, with those of the products that
are on (``products/registry.py``).

Everything except sign-in and connect.sh needs a signed-in user: a session cookie,
``Bearer <master key>`` or ``Bearer <personal API token>`` (reads only, ADR 0018).
connect.sh hands over a kubeconfig with a one-time code (ADR 0014). Other tools deliver alerts
with their source's own secret, which opens nothing else (ADR 0024). A public link's token opens one
stored copy of a report (ADR 0029).
"""

from collections.abc import Sequence

from fastapi import APIRouter, Depends

from kubeiq.api.v1 import (
    agent,
    ai,
    alerts,
    auth,
    chatbot,
    clusters,
    connect,
    fleet,
    git,
    gitops,
    mcp,
    mcp_sources,
    me,
    memory,
    metrics,
    oauth,
    oidc,
    projects,
    registries,
    rollouts,
    runbooks,
    settings,
    shares,
    tokens,
    two_factor,
    users,
    watch,
)
from kubeiq.api.v1 import autofix as autofix_api
from kubeiq.auth.deps import current_principal
from kubeiq.logsources import api as logsources_api
from kubeiq.products.insights import api as insights_api
from kubeiq.products.registry import Product


def create_router(products: Sequence[Product]) -> APIRouter:
    router = APIRouter(prefix="/api/v1")
    router.include_router(auth.router)
    # connect.sh and the kubeconfig it hands over: authorized by a one-time code, not a session.
    router.include_router(connect.public)
    # The KubeiQ Agent: install manifest, registration and tunnel, authorized by a code or token.
    router.include_router(agent.public)
    # Alerts from Alertmanager, PagerDuty and Opsgenie: authorized by the alert source's secret.
    router.include_router(alerts.public)
    # The chat bot: what Slack and Teams post, authorized by their own signatures (ADR 0047).
    router.include_router(chatbot.public)
    # The copy behind a public link to a report: authorized by the link's own token (ADR 0029).
    router.include_router(shares.public)
    # The company's OpenID Connect provider sends the browser back here (ADR 0039).
    router.include_router(oidc.public)
    # OAuth for the MCP endpoint (ADR 0054): metadata, registration, tokens. The MCP endpoint
    # itself checks its caller, to tell one without a token where to get one.
    router.include_router(oauth.public)
    router.include_router(mcp.router)
    for product in products:
        for open_router in product.open_routers:
            router.include_router(open_router)

    protected = APIRouter(dependencies=[Depends(current_principal)])
    protected.include_router(clusters.router)
    protected.include_router(ai.router)
    protected.include_router(me.router)
    protected.include_router(tokens.router)
    protected.include_router(two_factor.router)
    protected.include_router(connect.admin)
    protected.include_router(agent.admin)
    protected.include_router(fleet.router)
    protected.include_router(shares.router)
    protected.include_router(settings.router)
    protected.include_router(registries.router)
    protected.include_router(users.router)
    protected.include_router(projects.router)
    protected.include_router(watch.router)
    protected.include_router(alerts.router)
    protected.include_router(alerts.admin)
    protected.include_router(memory.router)
    protected.include_router(insights_api.router)
    protected.include_router(oidc.admin)
    protected.include_router(autofix_api.router)
    protected.include_router(gitops.router)
    protected.include_router(git.admin)
    protected.include_router(git.router)
    protected.include_router(rollouts.router)
    protected.include_router(logsources_api.admin)
    protected.include_router(logsources_api.router)
    protected.include_router(oauth.consent)
    protected.include_router(oauth.connections)
    protected.include_router(oauth.admin)
    protected.include_router(mcp_sources.router)
    protected.include_router(runbooks.router)
    protected.include_router(metrics.router)
    protected.include_router(chatbot.router)
    protected.include_router(chatbot.admin)
    for product in products:
        for product_router in product.routers:
            protected.include_router(product_router)
    router.include_router(protected)
    return router
