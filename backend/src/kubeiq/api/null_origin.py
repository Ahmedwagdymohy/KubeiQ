"""Headlamp's desktop app loads its pages from files, so its requests carry ``Origin: null``
(ADR 0059). Every page without an address of its own sends the same: a local file, a sandboxed
frame on any site. So ``null`` is never an allowed origin (``KUBEIQ_CORS_ORIGINS`` refuses it).

With ``KUBEIQ_HEADLAMP_DESKTOP`` on, this answers such a page in the one way that gives it
nothing it did not already hold: the four reads the plugin makes, only when the request carries a
personal API token and no cookie, and never with ``Access-Control-Allow-Credentials``. A page that
has no token learns nothing, and the sign-in cookie cannot be used through it.
"""

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from kubeiq.auth.tokens import PREFIX

NULL = "null"
# What integrations/headlamp-plugin/src/api.ts asks. All are GET.
PATHS = frozenset(
    {"/api/v1/auth/me", "/api/v1/clusters", "/api/v1/incidents", "/api/v1/fleet/health"}
)
_CREDENTIALS = "access-control-allow-credentials"


class NullOriginMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] not in PATHS:
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        if headers.get("origin") != NULL or "cookie" in headers:
            await self.app(scope, receive, send)
            return
        method = scope["method"]
        if method == "OPTIONS" and headers.get("access-control-request-method") == "GET":
            preflight = Response(
                status_code=204,
                headers={
                    "Access-Control-Allow-Origin": NULL,
                    "Access-Control-Allow-Methods": "GET",
                    "Access-Control-Allow-Headers": "authorization",
                    "Access-Control-Max-Age": "600",
                    "Vary": "Origin",
                },
            )
            await preflight(scope, receive, send)
            return
        if method != "GET" or not headers.get("authorization", "").startswith(f"Bearer {PREFIX}"):
            await self.app(scope, receive, send)
            return

        async def answer(message: Message) -> None:
            if message["type"] == "http.response.start":
                out = MutableHeaders(scope=message)
                del out[_CREDENTIALS]
                out["Access-Control-Allow-Origin"] = NULL
                out.add_vary_header("Origin")
            await send(message)

        await self.app(scope, receive, answer)
