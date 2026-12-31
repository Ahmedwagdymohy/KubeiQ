"""One JSON request to a Git host, to an address that was checked first.

github.com and gitlab.com must resolve to public addresses. A company's own GitHub Enterprise or
GitLab is usually on its private network, so private addresses are allowed for those hosts, as for
AI endpoints (ADR 0026), except on KubeiQ Cloud (ADR 0085). A cloud's metadata service, this
machine itself and plain HTTP never are.
Redirects are returned as errors, never followed: a token is only ever sent to the host it was
saved for. Blocks: call it from a thread.
"""

import json
import time
from typing import Any
from urllib.parse import urlsplit

from kubeiq.core import addresses, hosted, public_https
from kubeiq.git.models import GitError, NotFoundError, RefusedError

TIMEOUT = 15.0
MAX_ANSWER = 3 * 1024 * 1024
PUBLIC_HOSTS = {"github.com", "api.github.com", "gitlab.com"}


def checked_address(url: str) -> addresses.IPAddress:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host:
        raise GitError("The address must start with https://")
    try:
        found = addresses.resolve(url)
    except (OSError, UnicodeError) as exc:
        raise GitError(f"Could not find {host}") from exc
    if not found:
        raise GitError(f"Could not find {host}")
    for address in found:
        never = addresses.is_metadata(address) or address.is_loopback or address.is_unspecified
        if never or address.is_multicast or address.is_reserved:
            raise GitError(f"{host} is not an address KubeiQ calls")
        # On KubeiQ Cloud every Git host is a public one: the network around it is not the
        # customer's (ADR 0085).
        if (host in PUBLIC_HOSTS or hosted.is_hosted()) and not public_https.is_public(address):
            raise GitError(f"{host} did not resolve to a public address")
    return found[0]


def call(
    method: str,
    url: str,
    headers: dict[str, str],
    body: dict[str, Any] | None = None,
    *,
    timeout: float = TIMEOUT,
) -> Any:
    """The decoded JSON answer. Raises ``GitError`` with words for a person."""
    address = checked_address(url)
    payload = json.dumps(body).encode() if body is not None else None
    sent = {"Accept": "application/json", **headers}
    if payload is not None:
        sent["Content-Type"] = "application/json"
    host = urlsplit(url).hostname
    try:
        answer = public_https.send(
            method,
            url,
            address,
            sent,
            payload,
            deadline=time.monotonic() + timeout,
            max_bytes=MAX_ANSWER,
        )
    except public_https.FetchError as exc:
        raise GitError(f"{host}: {exc}") from exc
    status = answer.status
    if status in (401, 403):
        limited = answer.headers.get("X-RateLimit-Remaining") == "0" or status == 429
        if limited:
            raise GitError(f"{host} is limiting requests for this token. Try again later")
        raise RefusedError(
            f"{host} refused the token: it is wrong, expired or not allowed to do this"
            if status == 401
            else f"{host} does not allow this token to do that"
        )
    if status == 404:
        raise NotFoundError(f"{host} has no such repository or file, or the token may not see it")
    if status == 429:
        raise GitError(f"{host} is limiting requests for this token. Try again later")
    if 300 <= status < 400:
        raise GitError(f"{host} sent a redirect, which KubeiQ does not follow")
    if status == 409 or status == 422:
        raise GitError(f"{host} did not accept the change: {_reason(answer.body)}")
    if not 200 <= status < 300:
        failed = GitError(f"{host} answered with an error ({status})")
        failed.status = status
        raise failed
    if not answer.body:
        return None
    try:
        return json.loads(answer.body)
    except ValueError as exc:
        raise GitError(f"{host} sent an answer that is not JSON") from exc


def _reason(body: bytes) -> str:
    """The host's own short message. It names a branch or a file, never the token."""
    try:
        data = json.loads(body)
    except ValueError:
        return "no reason given"
    message = data.get("message") if isinstance(data, dict) else None
    if isinstance(message, list | dict):
        message = json.dumps(message)
    text = " ".join(str(message or "no reason given").split())
    return text[:200]
