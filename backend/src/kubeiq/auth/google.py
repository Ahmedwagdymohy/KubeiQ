"""Sign in with Google (ADR 0013): OpenID Connect with PKCE, verified ID tokens.

The flow runs on the server: the browser goes to Google and back to the callback, which trades
the code for an ID token, verifies its signature, audience, issuer, expiry and nonce, and only
then trusts the email in it.
"""

from dataclasses import dataclass
from typing import Any

import requests
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from google.oauth2 import id_token
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import oauth
from kubeiq.auth.oauth import SignInError
from kubeiq.settings import repository
from kubeiq.settings.crypto import decrypt

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - an endpoint, not a secret
STATE_COOKIE = "kubeiq_oauth"


class GoogleSignInError(SignInError):
    pass


@dataclass(frozen=True)
class GoogleConfig:
    client_id: str
    client_secret: str


def defaults() -> dict[str, Any]:
    return {"enabled": False, "client_id": "", "client_secret": None}


async def load_settings(session: AsyncSession) -> dict[str, Any]:
    return defaults() | (await repository.get_value(session, repository.GOOGLE_KEY) or {})


async def load_config(session: AsyncSession) -> GoogleConfig | None:
    """The saved configuration when Google sign-in is on and complete, else None."""
    saved = await load_settings(session)
    if not (saved["enabled"] and saved["client_id"] and saved["client_secret"]):
        return None
    return GoogleConfig(client_id=saved["client_id"], client_secret=decrypt(saved["client_secret"]))


def start(config: GoogleConfig, redirect_uri: str, next_path: str) -> tuple[str, str]:
    """The Google URL to send the browser to, and the sealed state to keep in a cookie."""
    flow = oauth.begin(next_path)
    url = oauth.authorize_url(
        AUTHORIZE_URL,
        config.client_id,
        redirect_uri,
        "openid email profile",
        flow,
        prompt="select_account",
    )
    return url, oauth.seal(flow)


def verified_email(config: GoogleConfig, code: str, redirect_uri: str, flow: dict[str, str]) -> str:
    """Trade the code for an ID token, verify it, and return its verified email (blocking)."""
    try:
        response = requests.post(
            TOKEN_URL,
            data={
                "code": code,
                "client_id": config.client_id,
                "client_secret": config.client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
                "code_verifier": flow["verifier"],
            },
            timeout=15,
        )
        token = response.json().get("id_token") if response.ok else None
        if not token:
            raise GoogleSignInError("failed")
        claims: dict[str, Any] = id_token.verify_oauth2_token(  # type: ignore[no-untyped-call]
            token, Request(), config.client_id
        )
    except (requests.RequestException, ValueError, GoogleAuthError) as exc:
        raise GoogleSignInError("failed") from exc
    if claims.get("nonce") != flow["nonce"] or not claims.get("email_verified"):
        raise GoogleSignInError("failed")
    return str(claims["email"]).lower()
