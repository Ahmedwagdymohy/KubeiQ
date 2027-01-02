"""Requests from this server to an address an admin typed.

Identity providers are often on private networks, so those are allowed. Cloud metadata services
never are, and redirects are not followed: one could lead where nobody checked (like the AI
endpoints of ADR 0026).
"""

import asyncio
import http.client
import json
import socket
import ssl
import urllib.error
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any
from urllib.parse import urlencode, urlsplit

from kubeiq.auth.oauth import SignInError
from kubeiq.auth.oidc.config import LOCAL, tls_context
from kubeiq.core import addresses, public_https
from kubeiq.core.config import get_settings

TIMEOUT = 10
MAX_BYTES = 1_000_000
# Anyone can start a sign-in, and a provider that is down keeps each one waiting. They wait here,
# not on the threads that talk to clusters.
_threads = ThreadPoolExecutor(8, thread_name_prefix="sso")


async def in_thread[**P, T](work: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """``asyncio.to_thread`` for everything that waits for, or checks an answer of, a provider."""
    call = partial(work, *args, **kwargs)
    return await asyncio.get_running_loop().run_in_executor(_threads, call)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def check_host(url: str) -> list[addresses.IPAddress]:
    """Refuse an address no identity provider can be at. Returns where it leads. Blocks on DNS."""
    host = urlsplit(url).hostname
    try:
        found = addresses.resolve(url)
    except (OSError, ValueError):
        raise SignInError("unavailable", f"Could not find {host}") from None
    if any(addresses.is_metadata(a) or a.is_multicast or a.is_unspecified for a in found):
        raise SignInError("unavailable", f"{host} is not an address an identity provider can be at")
    # On KubeiQ Cloud the private network around this server is not the customer's (ADR 0085).
    if get_settings().hosted and not (found and all(public_https.is_public(a) for a in found)):
        raise SignInError("unavailable", f"{host} is not on the public internet")
    return found


def check_url(url: str) -> list[addresses.IPAddress]:
    """The same for a web address, which also has to be encrypted unless it is this machine
    (on KubeiQ Cloud "this machine" is ours, so there it is always encrypted)."""
    parts = urlsplit(url)
    local = parts.scheme == "http" and parts.hostname in LOCAL and not get_settings().hosted
    if not parts.hostname or not (parts.scheme == "https" or local):
        raise SignInError("unavailable", "The identity provider gave an address without https")
    return check_host(url)


class _Pinned(urllib.request.HTTPSHandler):
    """Connects to the address that was checked, and still wants the certificate to be for the
    name. Looking the name up again to connect would let its owner answer differently."""

    def __init__(self, context: ssl.SSLContext, address: addresses.IPAddress) -> None:
        super().__init__(context=context)
        self._tls = context
        self._address = str(address)

    def https_open(self, req: urllib.request.Request) -> Any:
        tls, address = self._tls, self._address

        class Connection(http.client.HTTPSConnection):
            def connect(self) -> None:
                raw = socket.create_connection((address, self.port), self.timeout)
                self.sock = tls.wrap_socket(raw, server_hostname=self.host)

        return self.do_open(Connection, req, context=tls)


def request(
    url: str,
    ca_certificate: str = "",
    form: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes]:
    """(status, body). Raises ``SignInError`` when there is no answer; blocks."""
    found = check_url(url)
    tls = tls_context(ca_certificate)
    # Discovery, keys, the token endpoint and SAML metadata all pass here. On KubeiQ Cloud each
    # goes to the address just checked; redirects are never followed anywhere.
    https = (
        _Pinned(tls, found[0])
        if get_settings().hosted
        else urllib.request.HTTPSHandler(context=tls)
    )
    opener = urllib.request.build_opener(_NoRedirect, https)
    call = urllib.request.Request(  # noqa: S310 - the scheme is checked above
        url,
        data=urlencode(form).encode() if form is not None else None,
        headers={"Accept": "application/json", **(headers or {})},
    )
    host = urlsplit(url).hostname
    try:
        with opener.open(call, timeout=TIMEOUT) as answer:
            body = answer.read(MAX_BYTES + 1)
            code = int(answer.status)
    except urllib.error.HTTPError as exc:
        exc.close()
        return exc.code, b""
    except Exception as exc:
        # "from None": the request in the traceback holds the secret and the code.
        cause = getattr(exc, "reason", exc)
        raise SignInError("unavailable", f"Could not reach {host}: {_why(cause)}") from None
    if len(body) > MAX_BYTES:
        raise SignInError("unavailable", f"{host} sent more than an identity provider does")
    return code, body


def _why(cause: object) -> str:
    if "CERTIFICATE_VERIFY_FAILED" in str(cause):
        return "its certificate is not trusted. Add your authority's certificate"
    return type(cause).__name__ if isinstance(cause, Exception) else "no answer"


def get_json(url: str, ca_certificate: str = "", **kwargs: Any) -> dict[str, Any]:
    host = urlsplit(url).hostname
    code, body = request(url, ca_certificate, **kwargs)
    if 300 <= code < 400:
        raise SignInError("unavailable", f"{host} redirects elsewhere. Use the final address")
    if code != 200:
        raise SignInError("failed", f"{host} answered {code}")
    try:
        found = json.loads(body)
    except ValueError:
        found = None
    if not isinstance(found, dict):
        raise SignInError("failed", f"{host} did not answer with JSON")
    return found
