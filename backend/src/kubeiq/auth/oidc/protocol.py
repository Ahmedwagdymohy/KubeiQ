"""OpenID Connect: the authorization code flow with PKCE, for any provider with discovery.

The shape is Google sign-in (``auth/google.py``) and so are the state, nonce and PKCE parts
(``auth/oauth.py``). Here the endpoints and keys come from the provider's discovery document, and
the ID token is checked with PyJWT.
"""

import base64
import hmac
import threading
import time
from typing import Any
from urllib.parse import quote

import jwt
from pydantic import BaseModel

from kubeiq.auth import oauth
from kubeiq.auth.oauth import SignInError
from kubeiq.auth.oidc import outbound
from kubeiq.auth.oidc.config import Oidc
from kubeiq.auth.oidc.person import Person, address

# Public keys only. "none" and the HS family are not here, so a token cannot choose to be
# unsigned or to be "signed" with a value that is public.
KEY_TYPES = {
    **dict.fromkeys(("RS256", "RS384", "RS512", "PS256", "PS384", "PS512"), "RSA"),
    **dict.fromkeys(("ES256", "ES384", "ES512"), "EC"),
    "EdDSA": "OKP",
}
LEEWAY = 60
CACHE_SECONDS = 600
# A provider that cannot be reached is not asked again at once: anyone can open the sign-in page.
FAILED_SECONDS = 30


class Discovery(BaseModel):
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    token_endpoint_auth_methods_supported: list[str] = ["client_secret_basic"]


_cache: dict[tuple[str, str], tuple[float, Discovery | SignInError]] = {}
_cache_lock = threading.Lock()


def discover(config: Oidc, fresh: bool = False) -> Discovery:
    """The provider's endpoints (blocking). Kept for ten minutes, and a failure for half a
    minute, because anyone can open the sign-in page. ``fresh``: an admin is testing."""
    key = (config.issuer, config.ca_certificate)
    with _cache_lock:
        at, known = _cache.get(key, (0.0, None))
    age = time.monotonic() - at
    if isinstance(known, Discovery) and not fresh and age < CACHE_SECONDS:
        return known
    if isinstance(known, SignInError) and not fresh and age < FAILED_SECONDS:
        raise SignInError(known.code, known.reason)
    try:
        return _discover(config, key)
    except SignInError as exc:
        with _cache_lock:
            _cache.clear()
            _cache[key] = (time.monotonic(), exc)
        raise


def _discover(config: Oidc, key: tuple[str, str]) -> Discovery:
    url = f"{config.issuer.rstrip('/')}/.well-known/openid-configuration"
    document = outbound.get_json(url, config.ca_certificate)
    try:
        found = Discovery.model_validate(document)
    except ValueError:
        raise SignInError("failed", "The discovery document is incomplete") from None
    if found.issuer.rstrip("/") != config.issuer.rstrip("/"):
        raise SignInError("failed", "The provider names another issuer than the one saved")
    for endpoint in (found.authorization_endpoint, found.token_endpoint, found.jwks_uri):
        outbound.check_url(endpoint)
    with _cache_lock:
        _cache.clear()
        _cache[key] = (time.monotonic(), found)
    return found


def start(config: Oidc, flow: dict[str, str]) -> str:
    """Where to send the browser (blocking)."""
    scope = " ".join(dict.fromkeys(["openid", *config.scopes.split()]))
    return oauth.authorize_url(
        discover(config).authorization_endpoint, config.client_id, config.redirect_uri, scope, flow
    )


def finish(config: Oidc, code: str, flow: dict[str, str]) -> Person:
    """Trade the code for an ID token and check it (blocking)."""
    provider = discover(config)
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": config.redirect_uri,
        "code_verifier": flow["verifier"],
    }
    headers = {}
    methods = provider.token_endpoint_auth_methods_supported
    if "client_secret_basic" in methods or "client_secret_post" not in methods:
        pair = f"{quote(config.client_id, safe='')}:{quote(config.secret(), safe='')}"
        headers["Authorization"] = f"Basic {base64.b64encode(pair.encode()).decode()}"
    else:
        form |= {"client_id": config.client_id, "client_secret": config.secret()}
    answer = outbound.get_json(
        provider.token_endpoint, config.ca_certificate, form=form, headers=headers
    )
    token = answer.get("id_token")
    if not isinstance(token, str):
        raise SignInError("failed", "The provider sent no ID token")
    keys = outbound.get_json(provider.jwks_uri, config.ca_certificate).get("keys")
    claims = verify(token, keys, provider.issuer, config.client_id, flow["nonce"])
    return _person(config, claims)


def verify(token: str, keys: Any, issuer: str, client_id: str, nonce: str) -> dict[str, Any]:
    """The claims of an ID token that is signed by the provider, for us, now, for this sign-in."""
    try:
        header = jwt.get_unverified_header(token)
        algorithm = str(header.get("alg"))
        if algorithm not in KEY_TYPES:
            raise SignInError("failed", "The ID token uses a signature KubeiQ does not accept")
        claims: dict[str, Any] = jwt.decode(
            token,
            _key(keys, header.get("kid"), algorithm),
            algorithms=[algorithm],
            audience=client_id,
            issuer=issuer,
            leeway=LEEWAY,
            options={"require": ["iss", "sub", "aud", "exp", "iat"]},
        )
    except jwt.PyJWTError as exc:
        # The class says what was wrong; the message could repeat what the token holds.
        raise SignInError("failed", f"The ID token was refused: {type(exc).__name__}") from None
    audience = claims["aud"]
    party = claims.get("azp")
    if (isinstance(audience, list) and len(audience) > 1 and party is None) or (
        party is not None and party != client_id
    ):
        raise SignInError("failed", "The ID token was made for another application")
    if not hmac.compare_digest(str(claims.get("nonce", "")).encode(), nonce.encode()):
        raise SignInError("failed", "The ID token belongs to another sign-in")
    return claims


def _key(keys: Any, kid: Any, algorithm: str) -> Any:
    """The provider's key for this token. Only from its own key set: a key or an address inside
    the token is never looked at."""
    fitting = [
        k
        for k in (keys if isinstance(keys, list) else [])
        if isinstance(k, dict)
        and k.get("kty") == KEY_TYPES[algorithm]
        and k.get("use", "sig") == "sig"
        and k.get("alg", algorithm) == algorithm
        and (kid is None or k.get("kid") == kid)
    ]
    if len(fitting) != 1:
        raise SignInError("failed", "The provider has no key that fits the ID token")
    return jwt.PyJWK(fitting[0], algorithm=algorithm).key


def _person(config: Oidc, claims: dict[str, Any]) -> Person:
    groups = claims.get(config.groups_claim)
    if groups is None:
        # Entra ID leaves the groups out, with a pointer instead, when there are too many.
        pointers = claims.get("_claim_names")
        if isinstance(pointers, dict) and config.groups_claim in pointers:
            raise SignInError(
                "failed",
                "The provider left the groups out because this person has too many. Let it send "
                "only the groups assigned to KubeiQ",
            )
    names = [claims.get("preferred_username"), claims.get("name")]
    # Whether the provider vouches for the address. Some send the answer as text (Amazon Cognito).
    verified = claims.get("email_verified")
    stated = verified if isinstance(verified, bool) else str(verified).lower() == "true"
    # An address the provider disowns is not even a label.
    if verified is None or stated:
        names = [claims.get("email"), *names]
    # The way to an invitation is narrower: an address the provider says it verified. Anything
    # else people may be able to set for themselves, so an admin has to choose it (ADR 0039).
    mail: dict[str, str] = {}  # address: how it counts
    if stated or (verified is None and config.email_unstated):
        if found := address(claims.get("email")):
            mail[found] = "verified" if stated else "unstated"
    if config.email_from_username:
        if found := address(claims.get("preferred_username")):
            mail.setdefault(found, "username")
    return Person(
        kind="oidc",
        issuer=f"oidc:{config.issuer.rstrip('/')}",
        subject=str(claims["sub"]),
        names=tuple(n for n in names if isinstance(n, str)),
        groups=as_groups(groups),
        emails=tuple(mail),
        email_ways=tuple(mail.values()),
    )


def as_groups(value: Any) -> frozenset[str]:
    if isinstance(value, str):
        return frozenset({value})
    if isinstance(value, list):
        return frozenset(v for v in value if isinstance(v, str))
    return frozenset()


def test(config: Oidc) -> str:
    """Everything that can be checked without a person signing in (blocking)."""
    provider = discover(config, fresh=True)
    keys = outbound.get_json(provider.jwks_uri, config.ca_certificate).get("keys")
    usable = [
        k
        for k in (keys if isinstance(keys, list) else [])
        if isinstance(k, dict) and k.get("kty") in KEY_TYPES.values()
    ]
    if not usable:
        raise SignInError("failed", "The provider publishes no key KubeiQ can check tokens with")
    return (
        "The provider answers and its keys can be read. Only a real sign-in checks the client "
        "ID and the secret"
    )
