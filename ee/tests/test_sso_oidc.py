"""OpenID Connect: a real flow against a provider on this machine, and the ways to cheat it."""

import base64
import hashlib
import hmac
import json
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from tests.fake_oidc import CLIENT_SECRET, FakeOidc

from kubeiq.api.v1.oidc import FLOW_COOKIE
from kubeiq.auth import oauth
from kubeiq.auth.oauth import SignInError
from kubeiq.auth.oidc import outbound
from kubeiq.core import addresses, config
from office import CALLBACK, START, Office, access, error, me, oidc_settings, reason, sign_in


def test_a_new_person_gets_an_account_with_the_access_of_their_groups(
    on: Office, idp: FakeOidc
) -> None:
    idp.claims["groups"] = ["kubeiq-editors", "kubeiq-platform", "something-else"]
    browser, done = sign_in(on, idp, "/doctor")
    assert done.headers["location"] == "/doctor"
    found = me(browser)
    assert (found["username"], found["auth_provider"], found["builtin"]) == (
        "alice@acme.io",
        "oidc",
        False,
    )
    assert access(browser) == ("user", {"Shop": "editor", "Platform": "viewer"})
    assert done.headers["cache-control"] == "no-store"
    assert on.log("user.create")[0]["detail"] == "by OpenID Connect sign-in"
    assert on.log("auth.login", ok=True)[0]["detail"] == "OpenID Connect"


def test_the_login_page_offers_it(on: Office, idp: FakeOidc) -> None:
    offered = on.browser().get("/api/v1/auth/providers").json()
    assert offered == {
        "google": False,
        "sso": [
            {"id": "oidc", "label": "Company SSO", "path": "/auth/sso/oidc/start", "form": False}
        ],
    }
    on.put("oidc", **oidc_settings(idp, enabled=False))
    assert on.browser().get("/api/v1/auth/providers").json()["sso"] == []
    assert error(on.browser().get(START)) == "sso_off"


def test_nobody_outside_the_listed_groups_gets_in(on: Office, idp: FakeOidc) -> None:
    for groups in ([], ["kubeiq-viewer"], ["KUBEIQ-VIEWERS"], [{"name": "kubeiq-viewers"}], None):
        idp.claims["groups"] = groups
        browser, done = sign_in(on, idp)
        assert error(done) == "no_access"
        assert me(browser) is None
    assert on.names() == ["admin"]


def test_state_belongs_to_the_browser_that_started(on: Office, idp: FakeOidc) -> None:
    victim, attacker = on.browser(), on.browser()
    victim.get(START)
    back = idp.approve(attacker.get(START).headers["location"])
    assert error(victim.get(CALLBACK, params=back)) == "expired"  # login CSRF
    assert error(on.browser().get(CALLBACK, params=back)) == "expired"  # no cookie at all
    assert error(attacker.get(CALLBACK, params={"code": back["code"]})) == "expired"
    assert on.names() == ["admin"]


def test_an_old_sign_in_is_refused(
    on: Office, idp: FakeOidc, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = on.browser()
    back = idp.approve(browser.get(START).headers["location"])
    later = time.time() + oauth.MAX_AGE + 5
    monkeypatch.setattr(oauth.time, "time", lambda: later)
    assert error(browser.get(CALLBACK, params=back)) == "expired"


def test_the_nonce_ties_the_token_to_this_sign_in(on: Office, idp: FakeOidc) -> None:
    idp.claims["nonce"] = "of-another-sign-in"
    assert error(sign_in(on, idp)[1]) == "failed"
    idp.claims.clear()
    idp.without = {"nonce"}
    assert error(sign_in(on, idp)[1]) == "failed"
    assert on.log("auth.login", ok=False)[0]["detail"] == "The ID token belongs to another sign-in"


@pytest.mark.parametrize(
    ("claims", "why"),
    [
        ({"iss": "https://evil.example"}, "InvalidIssuerError"),
        ({"aud": "another-app"}, "InvalidAudienceError"),
        # Also for another application, and nothing says that it was made for us.
        ({"aud": ["another-app", "kubeiq-client"]}, "another application"),
        ({"aud": ["another-app", "kubeiq-client"], "azp": "another-app"}, "another application"),
        ({"azp": "another-app"}, "another application"),
        ({"exp": int(time.time()) - 3600}, "ExpiredSignatureError"),
        ({"iat": int(time.time()) + 3600}, "ImmatureSignatureError"),
        ({"sub": ""}, "no usable id"),
        ({"sub": "x" * 300}, "no usable id"),
        ({"sub": "person-1\0"}, "no usable id"),
        ({"sub": "\ud800"}, "no usable id"),
    ],
)
def test_a_token_that_is_not_for_us_or_not_for_now(
    on: Office, idp: FakeOidc, claims: dict[str, Any], why: str
) -> None:
    idp.claims = claims
    assert error(sign_in(on, idp)[1]) == "failed"
    assert why in reason(on)
    assert on.names() == ["admin"]


@pytest.mark.parametrize("claim", ["iss", "sub", "aud", "exp", "iat"])
def test_a_token_must_say_everything(on: Office, idp: FakeOidc, claim: str) -> None:
    idp.without = {claim}
    assert error(sign_in(on, idp)[1]) == "failed"
    assert "MissingRequiredClaimError" in reason(on)


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def _hs256_with_the_public_key(idp: FakeOidc) -> Callable[[dict[str, Any]], str]:
    pem = idp.key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )

    def sign(claims: dict[str, Any]) -> str:
        head = _b64(json.dumps({"alg": "HS256", "kid": "one"}).encode())
        text = f"{head}.{_b64(json.dumps(claims).encode())}"
        return f"{text}.{_b64(hmac.new(pem, text.encode(), hashlib.sha256).digest())}"

    return sign


def _own_key(idp: FakeOidc) -> Callable[[dict[str, Any]], str]:
    """Signed by the attacker, whose key travels in the token's header."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    header = {"kid": "one", "jwk": jwk, "jku": "https://evil.example/jwks"}
    return lambda claims: jwt.encode(claims, key, "RS256", headers=header)


def _changed_after_signing(idp: FakeOidc) -> Callable[[dict[str, Any]], str]:
    def sign(claims: dict[str, Any]) -> str:
        head, _, signature = idp.signed(claims).split(".")
        better = claims | {"groups": ["kubeiq-admins"]}
        return f"{head}.{_b64(json.dumps(better).encode())}.{signature}"

    return sign


@pytest.mark.parametrize(
    ("forge", "why"),
    [
        (lambda idp: lambda claims: jwt.encode(claims, None, "none"), "does not accept"),
        (
            lambda idp: lambda claims: jwt.encode(claims, CLIENT_SECRET.ljust(32), "HS256"),
            "does not accept",
        ),
        (_hs256_with_the_public_key, "does not accept"),
        (_own_key, "InvalidSignatureError"),
        (_changed_after_signing, "InvalidSignatureError"),
        (
            lambda idp: lambda claims: jwt.encode(claims, idp.key, "RS256", headers={"kid": "two"}),
            "no key that fits",
        ),
        (lambda idp: lambda claims: jwt.encode(claims, idp.key, "RS512"), "no key that fits"),
        (lambda idp: lambda claims: "not.a.token", "DecodeError"),
    ],
    ids=["none", "secret", "public-key", "own-key", "changed", "unknown", "other-alg", "junk"],
)
def test_forged_tokens(on: Office, idp: FakeOidc, forge: Any, why: str) -> None:
    idp.sign = forge(idp)
    assert error(sign_in(on, idp)[1]) == "failed"
    assert why in reason(on)
    assert on.names() == ["admin"]


def test_a_code_works_only_with_the_verifier_of_its_sign_in(on: Office, idp: FakeOidc) -> None:
    """PKCE: a code stolen on its way back is useless in the thief's own sign-in."""
    victim, thief = on.browser(), on.browser()
    stolen = idp.approve(victim.get(START).headers["location"])["code"]
    state = parse_qs(urlsplit(thief.get(START).headers["location"]).query)["state"][0]
    assert error(thief.get(CALLBACK, params={"code": stolen, "state": state})) == "failed"


def test_an_answer_from_another_provider(on: Office, idp: FakeOidc) -> None:
    browser = on.browser()
    back = idp.approve(browser.get(START).headers["location"])
    evil = back | {"iss": "https://evil.example"}
    assert error(browser.get(CALLBACK, params=evil)) == "failed"


def test_the_person_can_say_no(on: Office, idp: FakeOidc) -> None:
    browser = on.browser()
    state = idp.approve(browser.get(START).headers["location"])["state"]
    done = browser.get(CALLBACK, params={"error": "access_denied", "state": state})
    assert error(done) == "cancelled"


def test_discovery_must_name_the_saved_issuer_and_encrypted_addresses(
    on: Office, idp: FakeOidc
) -> None:
    for change in (
        {"issuer": "https://evil.example"},
        {"token_endpoint": "http://evil.example/token"},
        {"authorization_endpoint": "javascript:alert(1)"},
        {"jwks_uri": "file:///etc/passwd"},
        {"token_endpoint": "https://169.254.169.254/latest"},
    ):
        idp.discovery = change
        assert error(on.browser().get(START)) in ("failed", "unavailable")


def test_the_secret_does_not_follow_a_redirect(on: Office, idp: FakeOidc) -> None:
    idp.redirect_token = True
    assert error(sign_in(on, idp)[1]) == "unavailable"
    assert "/elsewhere" not in idp.requests


@pytest.mark.parametrize(
    ("address", "allowed"),
    [("10.0.0.5", True), ("192.168.1.9", True), ("169.254.169.254", False), ("0.0.0.0", False)],  # noqa: S104
)
def test_private_providers_are_fine_and_metadata_services_are_not(
    monkeypatch: pytest.MonkeyPatch, address: str, allowed: bool
) -> None:
    found = [(2, 1, 6, "", (address, 443))]
    monkeypatch.setattr(addresses.socket, "getaddrinfo", lambda *_, **__: found)
    if allowed:
        outbound.check_url("https://idp.corp.internal")
    else:
        with pytest.raises(SignInError):
            outbound.check_url("https://idp.corp.internal")


def test_on_kubeiq_cloud_a_provider_must_be_on_the_public_internet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The private network around a hosted KubeiQ is not the customer's (ADR 0085)."""
    monkeypatch.setenv("KUBEIQ_HOSTED", "true")
    monkeypatch.setenv("KUBEIQ_SECRET_KEY", "a-test-encryption-key")
    config.get_settings.cache_clear()
    try:
        for address, allowed in (
            ("10.0.0.5", False),
            ("127.0.0.1", False),
            ("93.184.216.34", True),
        ):
            found = [(2, 1, 6, "", (address, 443))]
            monkeypatch.setattr(addresses.socket, "getaddrinfo", lambda *_, _f=found, **__: _f)
            if allowed:
                outbound.check_url("https://idp.example.com")
                outbound.check_host("ldaps://idp.example.com:636")
            else:
                with pytest.raises(SignInError, match="public internet"):
                    outbound.check_url("https://idp.example.com")
                with pytest.raises(SignInError, match="public internet"):
                    outbound.check_host("ldaps://idp.example.com:636")
    finally:
        monkeypatch.delenv("KUBEIQ_HOSTED")
        config.get_settings.cache_clear()


def test_no_unsafe_way_on_after_sign_in(on: Office, idp: FakeOidc) -> None:
    for unsafe in ("//evil.example", "https://evil.example", "/\\evil.example", "/a\r\nb"):
        assert sign_in(on, idp, unsafe)[1].headers["location"] == "/"


def test_nothing_secret_is_logged(
    on: Office, idp: FakeOidc, capfd: pytest.CaptureFixture[str]
) -> None:
    tokens: list[str] = []

    def sign(claims: dict[str, Any]) -> str:
        tokens.append(idp.signed(claims))
        return tokens[-1]

    idp.sign = sign
    browser, _ = sign_in(on, idp)
    idp.claims = {"aud": "another-app"}
    sign_in(on, idp)
    session = browser.cookies["kubeiq_session"]
    out = "".join(capfd.readouterr()) + json.dumps(on.admin.get("/api/v1/audit").json())
    for secret in (*tokens, CLIENT_SECRET, session, "person-1"):
        assert secret not in out


def test_the_flow_cookie_is_closed(on: Office, idp: FakeOidc) -> None:
    start = on.browser().get(START)
    cookie = start.headers["set-cookie"]
    assert cookie.startswith(FLOW_COOKIE) and "HttpOnly" in cookie and "SameSite=lax" in cookie
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    assert state not in cookie  # encrypted


def test_too_many_groups_says_so(on: Office, idp: FakeOidc) -> None:
    idp.without = {"groups"}
    idp.claims = {"_claim_names": {"groups": "src1"}}
    assert error(sign_in(on, idp)[1]) == "failed"
    assert "too many" in on.log("auth.login", ok=False)[0]["detail"]
