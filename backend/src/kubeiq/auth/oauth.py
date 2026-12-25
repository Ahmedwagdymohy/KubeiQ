"""What sign-ins that go to another site and come back share: Google (ADR 0013) and the identity
providers an extension adds (ADR 0031).

``begin`` makes the secrets of one sign-in. They wait in the browser, sealed in a short-lived
HttpOnly cookie, and ``unseal`` gives them back only to the answer that belongs to them.
"""

import base64
import hashlib
import json
import secrets
import time
from urllib.parse import urlencode, urlsplit

from kubeiq.settings.crypto import decrypt, encrypt

MAX_AGE = 600  # seconds from leaving KubeiQ to coming back


class SignInError(Exception):
    """Why a sign-in was refused. ``code`` is what the login page explains; ``reason`` is for the
    activity log and never holds anything the other side sent."""

    def __init__(self, code: str, reason: str | None = None) -> None:
        super().__init__(reason or code)
        self.code = code
        self.reason = reason or code


def begin(next_path: str, **extra: str) -> dict[str, str]:
    """The secrets of a new sign-in, and what KubeiQ has to remember about it."""
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    return {"state": state, "nonce": nonce, "verifier": verifier, "next": next_path} | extra


def seal(flow: dict[str, str]) -> str:
    return encrypt(json.dumps(flow | {"at": str(int(time.time()))}))


def open_flow(cookie: str | None) -> dict[str, str]:
    """The sign-in this browser started, while it is not too old."""
    try:
        saved: dict[str, str] = json.loads(decrypt(cookie or ""))
        fresh = time.time() - int(saved["at"]) <= MAX_AGE
    except Exception as exc:
        raise SignInError("expired") from exc
    if not fresh:
        raise SignInError("expired")
    return saved


def unseal(cookie: str | None, state: str | None) -> dict[str, str]:
    """``open_flow``, if the state that came back is the one this browser was sent off with."""
    saved = open_flow(cookie)
    if not state or not secrets.compare_digest(saved["state"].encode(), state.encode()):
        raise SignInError("expired")
    return saved


def authorize_url(
    endpoint: str, client_id: str, redirect_uri: str, scope: str, flow: dict[str, str], **more: str
) -> str:
    """Where to send the browser: the authorization code flow with PKCE (RFC 7636)."""
    challenge = base64.urlsafe_b64encode(hashlib.sha256(flow["verifier"].encode()).digest())
    query = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": scope,
        "state": flow["state"],
        "nonce": flow["nonce"],
        "code_challenge": challenge.rstrip(b"=").decode(),
        "code_challenge_method": "S256",
        **more,
    }
    return f"{endpoint}{'&' if urlsplit(endpoint).query else '?'}{urlencode(query)}"
