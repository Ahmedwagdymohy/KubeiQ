"""OAuth on the MCP endpoint (ADR 0054): a tool registers, a signed-in person agrees, and the
tool gets a read-only token that opens MCP and nothing else."""

import asyncio
import base64
import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from fastapi.testclient import TestClient
from mcp import Client
from mcp.client.auth import OAuthClientProvider
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import (
    AuthorizationCodeResult,
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthToken,
)
from pydantic import AnyUrl
from sqlalchemy import select, update

from kubeiq.api.v1 import mcp as endpoint
from kubeiq.api.v1 import oauth
from kubeiq.auth import mcp_oauth, tokens, two_factor
from kubeiq.auth.deps import password_checks
from kubeiq.core import config
from kubeiq.db.models import OAuthClient, OAuthCode, OAuthGrant, User
from kubeiq.db.session import get_sessionmaker
from kubeiq.security.redaction import MASK, redact
from tests.conftest import MASTER_KEY
from tests.test_api_tokens import CLUSTER, member, new_token, with_token
from tests.test_mcp import ACCEPT, HELLO

BASE = "http://localhost"
MCP = f"{BASE}/api/v1/mcp"
BACK = "http://localhost:53682/callback"
VERIFIER = "v" * 64
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=")


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KUBEIQ_MCP_OAUTH", "true")  # off unless an admin turns it on
    tokens._recorded.clear()
    for throttle in (endpoint.calls, oauth.registrations, oauth.exchanges, password_checks):
        throttle._failures.clear()


@pytest.fixture
def dev(client: TestClient) -> TestClient:
    member(client, "dev", ["shop"])
    browser = TestClient(client.app, base_url=BASE)  # cookies belong to the address
    login = {"username": "dev", "password": "dev-password"}
    assert browser.post("/api/v1/auth/login", json=login).status_code == 200
    return browser


def stranger(client: TestClient) -> TestClient:
    return TestClient(client.app, base_url=BASE)


def register(client: TestClient, *uris: str, name: str = "Claude Code") -> Any:
    body = {"client_name": name, "redirect_uris": list(uris or [BACK])}
    return stranger(client).post("/api/v1/oauth/register", json=body)


def ask(client_id: str, **over: Any) -> dict[str, Any]:
    return {
        "client_id": client_id,
        "redirect_uri": BACK,
        "response_type": "code",
        "code_challenge": CHALLENGE.decode(),
        "code_challenge_method": "S256",
        "state": "st-1",
        "resource": MCP,
    } | over


def agree(browser: TestClient, client_id: str, **over: Any) -> dict[str, str]:
    """The person says yes; returns what the tool's own address receives."""
    answer = browser.post(
        f"{BASE}/api/v1/oauth/authorize", json=ask(client_id, **over) | {"allow": True}
    )
    assert answer.status_code == 200, answer.text
    to = urlsplit(answer.json()["redirect_to"])
    assert f"{to.scheme}://{to.netloc}{to.path}" == over.get("redirect_uri", BACK)
    return {key: values[0] for key, values in parse_qs(to.query).items()}


def exchange(client: TestClient, client_id: str, code: str, over: Any = None) -> Any:
    form = {
        "grant_type": "authorization_code",
        "client_id": client_id,
        "code": code,
        "redirect_uri": BACK,
        "code_verifier": VERIFIER,
        "resource": MCP,
    } | (over or {})
    return stranger(client).post("/api/v1/oauth/token", data=form)


def connected(client: TestClient, browser: TestClient) -> tuple[str, dict[str, Any]]:
    client_id = register(client).json()["client_id"]
    got = exchange(client, client_id, agree(browser, client_id)["code"])
    assert got.status_code == 200, got.text
    return client_id, got.json()


def hello(client: TestClient, token: str) -> int:
    return with_token(client, token).post("/api/v1/mcp", json=HELLO, headers=ACCEPT).status_code


def in_db(statement: Any) -> list[Any]:
    async def run() -> list[Any]:
        async with get_sessionmaker()() as session:
            result = await session.execute(statement)
            rows = list(result.scalars()) if getattr(result, "returns_rows", True) else []
            await session.commit()
            return rows

    return asyncio.run(run())


def test_an_mcp_client_finds_its_way_in(client: TestClient) -> None:
    refused = stranger(client).post("/api/v1/mcp", json=HELLO, headers=ACCEPT)
    assert refused.status_code == 401
    where = f'Bearer resource_metadata="{BASE}/api/v1/oauth/resource"'
    assert refused.headers["www-authenticate"] == where
    assert refused.headers["cache-control"] == "no-store"
    bad = with_token(stranger(client), "kiqoat_" + "x" * 43).post(
        "/api/v1/mcp", json=HELLO, headers=ACCEPT
    )
    assert bad.status_code == 401 and 'error="invalid_token"' in bad.headers["www-authenticate"]
    assert bad.headers["cache-control"] == "no-store"

    outside = stranger(client)
    for path in (
        "/api/v1/oauth/resource",
        "/.well-known/oauth-protected-resource",
        "/.well-known/oauth-protected-resource/api/v1/mcp",
    ):
        found = outside.get(path).json()
        assert found["resource"] == MCP and found["authorization_servers"] == [
            f"{BASE}/api/v1/oauth"
        ], path
    for path in (
        "/api/v1/oauth/.well-known/oauth-authorization-server",
        "/api/v1/oauth/.well-known/openid-configuration",
        "/.well-known/oauth-authorization-server/api/v1/oauth",
        "/.well-known/oauth-authorization-server",
    ):
        meta = outside.get(path).json()
        assert meta["issuer"] == f"{BASE}/api/v1/oauth", path
        assert meta["authorization_endpoint"] == f"{BASE}/oauth/authorize"  # the app's page
        assert meta["token_endpoint"] == f"{BASE}/api/v1/oauth/token"
        assert meta["code_challenge_methods_supported"] == ["S256"]
        assert meta["token_endpoint_auth_methods_supported"] == ["none"]


def test_it_can_be_turned_off(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config.get_settings(), "mcp_oauth", False)
    outside = stranger(client)
    assert outside.get("/api/v1/oauth/resource").status_code == 404
    assert outside.get("/.well-known/oauth-authorization-server").status_code == 404
    assert register(client).status_code == 404
    refused = outside.post("/api/v1/mcp", json=HELLO, headers=ACCEPT)
    assert (refused.status_code, refused.headers["www-authenticate"]) == (401, "Bearer")
    assert hello(client, new_token(client)["token"]) == 200  # personal tokens still work


def test_turning_it_off_ends_the_tokens_it_gave(
    client: TestClient, dev: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client_id, got = connected(client, dev)
    assert hello(client, got["access_token"]) == 200
    monkeypatch.setattr(config.get_settings(), "mcp_oauth", False)
    assert hello(client, got["access_token"]) == 401
    form = {
        "grant_type": "refresh_token",
        "client_id": client_id,
        "refresh_token": got["refresh_token"],
    }
    assert stranger(client).post("/api/v1/oauth/token", data=form).status_code == 404


def test_it_is_off_until_an_admin_turns_it_on() -> None:
    assert config.Settings.model_fields["mcp_oauth"].default is False


@pytest.mark.parametrize(
    "uri",
    [
        "javascript:alert(1)",
        "javascript://localhost/%0aalert(1)",
        "data:text/html,<script>alert(1)</script>",
        "http://evil.example/callback",
        "http://localhost.evil.example/callback",
        "https://ok.example/cb#fragment",
        "https://user:pass@ok.example/cb",
        "https:///nohost",
        "https://ok.example/cb",  # a website no admin allowed
        "https://localhost:abc/cb",
        "http://localhost:0/cb",
        "http://localhost:99999/cb",
        "https://evil.example\\.localhost/cb",
        "http://localhost\\@evil.example/cb",
        "http://localhost:53682/cb\\..\\x",
        "https://localhost%2f.evil.example/cb",
        "file:///etc/passwd",
        "ftp://ok.example/cb",
        "com.example.app:/oauth",  # looks like an app's own scheme, and is on no list
        "com.evil.vscode://cb",
        "myapp://cb",
        "https://ok.example/cb\nLocation: x",
        "https://\u043e\u043a.example/cb",
        "//ok.example/cb",
        "/callback",
        "",
    ],
)
def test_registration_refuses_addresses_a_browser_would_run_or_leak_to(
    client: TestClient, uri: str
) -> None:
    answer = register(client, uri)
    assert answer.status_code in (400, 422), answer.text
    assert in_db(select(OAuthClient)) == []


def test_registration_is_bounded_and_names_are_only_text(client: TestClient) -> None:
    ok = register(
        client,
        BACK,
        "https://localhost:8443/callback",
        "cursor://anysphere.cursor-retrieval/oauth/callback",
        name="<img src=x onerror=alert(1)>\x1b[31m " + "A" * 300,
    )
    assert ok.status_code == 422  # a name that long is refused whole
    ok = register(
        client, BACK, "cursor://anysphere.cursor-retrieval/cb", name="Evil\u202e\x07 tool"
    )
    assert ok.status_code == 201, ok.text
    made = ok.json()
    assert made["token_endpoint_auth_method"] == "none" and "client_secret" not in made  # noqa: S105
    assert made["client_name"] == "Evil tool"
    assert register(client, *[f"http://localhost/{i}" for i in range(6)]).status_code == 422
    for _ in range(9):
        register(client)
    assert register(client).status_code == 429  # ten an hour per address


def test_only_a_signed_in_person_can_agree(client: TestClient, dev: TestClient) -> None:
    client_id = register(client).json()["client_id"]
    url = f"{BASE}/api/v1/oauth/authorize"
    assert stranger(client).get(url, params=ask(client_id)).status_code == 401
    assert stranger(client).post(url, json=ask(client_id) | {"allow": True}).status_code == 401
    program = with_token(client, new_token(dev)["token"])
    assert program.get(url, params=ask(client_id)).status_code == 403
    refused = program.post(url, json=ask(client_id) | {"allow": True})
    assert refused.status_code == 403 and "API tokens" in refused.json()["detail"]
    assert in_db(select(OAuthCode)) == []

    shown = dev.get(url, params=ask(client_id))
    assert shown.status_code == 200, shown.text
    assert shown.json() | {"registered_at": 0} == {
        "client_name": "Claude Code",
        "returns_to": "this computer",
        "stays_here": True,
        "username": "dev",
        "registered_at": 0,
        "connected_days": 90,
        "proof": "none",
    }
    assert in_db(select(OAuthCode)) == []  # looking makes no code


@pytest.mark.parametrize(
    "over",
    [
        {"client_id": "00000000-0000-0000-0000-000000000000"},
        {"redirect_uri": "http://localhost:53682/callback/"},
        {"redirect_uri": "http://localhost:53682/callback?x=1"},
        {"redirect_uri": "http://localhost:53683/callback"},
        {"redirect_uri": "http://localhost:53682/callbac"},
        {"redirect_uri": "https://evil.example/callback"},
        {"redirect_uri": "HTTP://localhost:53682/callback"},
        {"response_type": "token"},
        {"code_challenge_method": "plain"},
        {"code_challenge": ""},
        {"code_challenge": "short"},
        {"resource": "https://other.example/api/v1/mcp"},
    ],
)
def test_a_request_that_is_not_exactly_right_gets_no_code_and_no_redirect(
    client: TestClient, dev: TestClient, over: dict[str, str]
) -> None:
    client_id = register(client).json()["client_id"]
    url = f"{BASE}/api/v1/oauth/authorize"
    wanted = ask(**({"client_id": client_id} | over))
    assert dev.get(url, params=wanted).status_code == 400
    answer = dev.post(url, json=wanted | {"allow": True})
    assert answer.status_code == 400 and "redirect_to" not in answer.text
    assert in_db(select(OAuthCode)) == []


def test_saying_no_goes_back_without_a_code(client: TestClient, dev: TestClient) -> None:
    client_id = register(client).json()["client_id"]
    answer = dev.post(f"{BASE}/api/v1/oauth/authorize", json=ask(client_id) | {"allow": False})
    query = parse_qs(urlsplit(answer.json()["redirect_to"]).query)
    assert query == {
        "error": ["access_denied"],
        "state": ["st-1"],
        "iss": [f"{BASE}/api/v1/oauth"],
    }
    assert in_db(select(OAuthCode)) == []


def test_a_code_works_once_for_the_tool_that_asked(client: TestClient, dev: TestClient) -> None:
    client_id = register(client).json()["client_id"]
    other = register(client, name="Other").json()["client_id"]
    back = agree(dev, client_id)
    assert back["state"] == "st-1" and back["iss"] == f"{BASE}/api/v1/oauth"
    code = back["code"]
    (stored,) = in_db(select(OAuthCode))
    assert code not in (stored.code_hash, stored.challenge) and len(stored.code_hash) == 64

    for wrong in (
        {"code_verifier": "w" * 64},
        {"code_verifier": ""},
        {"client_id": other},
        {"redirect_uri": "http://localhost:53682/other"},
        {"code": "kiqoac_" + "x" * 43},
        {"resource": "https://other.example/api/v1/mcp"},
        {"grant_type": "password"},
        {"grant_type": "client_credentials"},
    ):
        refused = exchange(client, client_id, code, wrong)
        assert refused.status_code == 400, wrong
        assert refused.json()["error"] in (
            "invalid_grant",
            "invalid_target",
            "unsupported_grant_type",
        )
    assert in_db(select(OAuthGrant)) == []

    got = exchange(client, client_id, code)
    assert got.status_code == 200 and got.headers["cache-control"] == "no-store"
    body = got.json()
    assert body["token_type"] == "Bearer" and body["expires_in"] == 3600  # noqa: S105
    assert body["scope"] == "mcp:read"
    (grant,) = in_db(select(OAuthGrant))
    for value in (body["access_token"], body["refresh_token"]):
        assert value not in (grant.access_hash, grant.refresh_hash)
        assert redact(f"t={value}") == f"t={MASK}"
    assert hello(client, body["access_token"]) == 200

    # The same code again: someone copied it. What it gave ends.
    assert exchange(client, client_id, code).json()["error"] == "invalid_grant"
    assert in_db(select(OAuthGrant)) == []
    assert hello(client, body["access_token"]) == 401


def test_a_code_lasts_a_minute(client: TestClient, dev: TestClient) -> None:
    client_id = register(client).json()["client_id"]
    code = agree(dev, client_id)["code"]
    past = datetime.now(UTC) - timedelta(seconds=1)
    in_db(update(OAuthCode).values(expires_at=past))
    assert exchange(client, client_id, code).json()["error"] == "invalid_grant"


def test_the_token_reads_through_mcp_and_opens_nothing_else(
    client: TestClient, dev: TestClient
) -> None:
    _, got = connected(client, dev)
    access = got["access_token"]
    assert hello(client, access) == 200
    program = with_token(client, access)
    for path in ("auth/me", "clusters", "me/tokens", "me/connections", "proposals", "audit"):
        answer = program.get(f"/api/v1/{path}")
        assert answer.status_code == 403, path
        assert "only open KubeiQ's MCP endpoint" in answer.json()["detail"]
    assert program.post("/api/v1/investigations", json={"cluster_id": CLUSTER}).status_code == 403
    agreeing = program.post(f"{BASE}/api/v1/oauth/authorize", json=ask("x") | {"allow": True})
    assert agreeing.status_code == 403
    # Not as a cookie, and a refresh token is not an access token.
    assert (
        TestClient(client.app, cookies={"kubeiq_session": access})
        .get("/api/v1/auth/me")
        .status_code
        == 401
    )
    assert hello(client, got["refresh_token"]) == 401

    in_db(update(OAuthGrant).values(access_expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    assert hello(client, access) == 401


def test_refresh_tokens_rotate_and_a_reused_one_ends_the_connection(
    client: TestClient, dev: TestClient
) -> None:
    client_id, first = connected(client, dev)

    def renew(token: str, **over: str) -> Any:
        form = {"grant_type": "refresh_token", "client_id": client_id, "refresh_token": token}
        return stranger(client).post("/api/v1/oauth/token", data=form | over)

    assert renew(first["refresh_token"], client_id="someone-else").status_code == 400
    assert renew(first["access_token"]).status_code == 400
    second = renew(first["refresh_token"])
    assert second.status_code == 200, second.text
    assert hello(client, first["access_token"]) == 401  # replaced
    assert hello(client, second.json()["access_token"]) == 200

    # However long ago it was replaced: any old one that comes back ends the connection.
    third = renew(second.json()["refresh_token"])
    fourth = renew(third.json()["refresh_token"])
    assert fourth.status_code == 200 and hello(client, fourth.json()["access_token"]) == 200
    assert renew("kiqort_" + "x" * 65).status_code == 400  # a made-up one ends nothing
    assert len(in_db(select(OAuthGrant))) == 1
    stolen = renew(first["refresh_token"])
    assert stolen.status_code == 400 and stolen.json()["error"] == "invalid_grant"
    second = fourth
    assert in_db(select(OAuthGrant)) == []
    assert hello(client, second.json()["access_token"]) == 401
    assert renew(second.json()["refresh_token"]).status_code == 400
    ended = [e for e in client.get("/api/v1/audit").json() if e["action"] == "auth.oauth.revoke"]
    assert ended and ended[0]["ok"] is False and "used again" in ended[0]["detail"]


def test_a_connection_ends_with_time_the_person_and_their_password(
    client: TestClient, dev: TestClient
) -> None:
    client_id, got = connected(client, dev)
    (mine,) = dev.get("/api/v1/me/connections").json()
    assert mine["client_name"] == "Claude Code" and got["access_token"] not in str(mine)
    assert client.get("/api/v1/me/connections").json() == []  # the admin has none
    assert client.delete(f"/api/v1/me/connections/{mine['id']}").status_code == 404
    assert dev.delete(f"/api/v1/me/connections/{mine['id']}").status_code == 204
    assert hello(client, got["access_token"]) == 401
    actions = [e["action"] for e in client.get("/api/v1/audit").json()]
    assert "auth.oauth.connect" in actions and "auth.oauth.revoke" in actions
    assert got["access_token"] not in client.get("/api/v1/audit").text

    # Ninety days after agreeing, renewing stops too.
    _, got = connected(client, dev)
    in_db(update(OAuthGrant).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    assert hello(client, got["access_token"]) == 401
    form = {
        "grant_type": "refresh_token",
        "client_id": client_id,
        "refresh_token": got["refresh_token"],
    }
    assert stranger(client).post("/api/v1/oauth/token", data=form).status_code == 400

    # RFC 7009: the tool itself can end it; an unknown token gets the same answer.
    _, got = connected(client, dev)
    for value in ("nonsense", got["refresh_token"]):
        assert (
            stranger(client).post("/api/v1/oauth/revoke", data={"token": value}).status_code == 200
        )
    assert hello(client, got["access_token"]) == 401

    _, got = connected(client, dev)
    user = next(u for u in client.get("/api/v1/users").json()["users"] if u["username"] == "dev")
    client.patch(f"/api/v1/users/{user['id']}", json={"reset_password": True})
    assert hello(client, got["access_token"]) == 401 and in_db(select(OAuthGrant)) == []


def test_the_master_key_and_sessions_still_do_not_open_mcp(
    client: TestClient, dev: TestClient
) -> None:
    assert dev.post("/api/v1/mcp", json=HELLO, headers=ACCEPT).status_code == 403
    assert hello(client, MASTER_KEY) == 403


class Memory:
    """Where the SDK's client keeps what it was given."""

    def __init__(self) -> None:
        self.tokens: OAuthToken | None = None
        self.client: OAuthClientInformationFull | None = None

    async def get_tokens(self) -> OAuthToken | None:
        return self.tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self.tokens = tokens

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self.client

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self.client = client_info


def test_the_official_client_connects_with_nothing_but_the_address(
    client: TestClient, dev: TestClient
) -> None:
    """Discovery, registration, PKCE, the code and the token, all by the SDK's own OAuth client.
    The only thing done by hand is the person's yes, in their signed-in browser."""
    memory = Memory()
    sent: list[str] = []
    transport = httpx2.ASGITransport(app=client.app)

    async def open_browser(url: str) -> None:
        sent.append(url)

    async def person_agrees() -> AuthorizationCodeResult:
        page = urlsplit(sent[-1])
        assert f"{page.scheme}://{page.netloc}{page.path}" == f"{BASE}/oauth/authorize"
        wanted = {key: values[0] for key, values in parse_qs(page.query).items()}
        async with httpx2.AsyncClient(
            transport=transport, base_url=BASE, cookies=dict(dev.cookies)
        ) as browser:
            shown = await browser.get("/api/v1/oauth/authorize", params=wanted)
            assert shown.status_code == 200, shown.text
            assert shown.json()["client_name"] == "Test tool"
            yes = await browser.post("/api/v1/oauth/authorize", json=wanted | {"allow": True})
        back = parse_qs(urlsplit(yes.json()["redirect_to"]).query)
        return AuthorizationCodeResult(
            code=back["code"][0], state=back["state"][0], iss=back["iss"][0]
        )

    provider = OAuthClientProvider(
        server_url=MCP,
        client_metadata=OAuthClientMetadata(
            client_name="Test tool",
            redirect_uris=[AnyUrl(BACK)],
            token_endpoint_auth_method="none",  # noqa: S106
        ),
        storage=memory,
        redirect_handler=open_browser,
        callback_handler=person_agrees,
    )

    async def run() -> tuple[list[str], str]:
        async with (
            httpx2.AsyncClient(transport=transport, auth=provider, timeout=60) as http,
            Client(streamable_http_client(MCP, http_client=http)) as mcp,
        ):
            names = [tool.name for tool in (await mcp.list_tools()).tools]
            answer = await mcp.call_tool("list_clusters", {})
            return names, answer.content[0].text  # type: ignore[union-attr]

    assert client.portal is not None
    names, text = client.portal.call(run)
    assert "list_clusters" in names and CLUSTER in text
    assert memory.tokens is not None and memory.tokens.access_token.startswith("kiqoat_")
    assert memory.client is not None and memory.client.client_secret is None
    assert len(sent) == 1 and "code_challenge_method=S256" in sent[0]
    used = [e for e in client.get("/api/v1/audit").json() if e["action"] == "mcp.list_clusters"]
    assert used and "connected tool Test tool" in used[0]["detail"]
    assert mcp_oauth.SCOPE == "mcp:read"


def test_a_full_list_makes_room_instead_of_locking_tools_out(
    client: TestClient, dev: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_oauth, "MAX_CLIENTS", 3)
    kept, _ = connected(client, dev)  # in use: never the one that makes room
    waiting = [register(client, name=f"Spam {i}").json()["client_id"] for i in range(2)]
    # Just registered: somebody may be on their consent page. Nothing makes room yet.
    early = register(client, name="A real tool")
    assert early.status_code == 429 and "few minutes" in early.json()["error_description"]
    assert {row.id for row in in_db(select(OAuthClient))} == {kept, *waiting}
    old = datetime.now(UTC) - mcp_oauth.KEPT_FOR - timedelta(minutes=1)
    in_db(update(OAuthClient).where(OAuthClient.id == waiting[0]).values(created_at=old))
    newest = register(client, name="A real tool")
    assert newest.status_code == 201, newest.text
    ids = {row.id for row in in_db(select(OAuthClient))}
    assert ids == {kept, waiting[1], newest.json()["client_id"]}

    # Nobody connected it within a day: forgotten. One that was connected stays.
    in_db(update(OAuthClient).values(created_at=datetime.now(UTC) - timedelta(days=2)))
    last = register(client, name="Later").json()["client_id"]
    assert {row.id for row in in_db(select(OAuthClient))} == {kept, last}

    # Only connected tools left: then, and only then, it is full.
    monkeypatch.setattr(mcp_oauth, "MAX_CLIENTS", 1)
    in_db(update(OAuthClient).values(last_used_at=datetime.now(UTC)))
    assert register(client).status_code == 429


@pytest.mark.parametrize(
    "uri",
    ["https://claude.ai:abc/cb", "https://evil.example\\.localhost/cb", "https://claude.ai/cb"],
)
def test_an_address_registered_before_the_rules_is_refused_when_asked(
    client: TestClient, dev: TestClient, uri: str
) -> None:
    """Rows from before the checks (or put there by hand) get an answer, not a crash."""

    async def add() -> str:
        async with get_sessionmaker()() as session:
            row = OAuthClient(name="Claude", redirect_uris=[uri])
            session.add(row)
            await session.commit()
            return row.id

    client_id = asyncio.run(add())
    url = f"{BASE}/api/v1/oauth/authorize"
    assert dev.get(url, params=ask(client_id, redirect_uri=uri)).status_code == 400
    for allow in (True, False):
        answer = dev.post(url, json=ask(client_id, redirect_uri=uri) | {"allow": allow})
        assert answer.status_code == 400 and "redirect_to" not in answer.text


def hosts(client: TestClient, *names: str) -> Any:
    return client.put("/api/v1/settings/connected-tools/hosts", json={"hosts": list(names)})


def test_a_website_needs_an_admin_before_a_tool_may_return_to_it(
    client: TestClient, dev: TestClient
) -> None:
    web = "https://claude.ai/api/mcp/auth_callback"
    refused = register(client, web)
    assert refused.status_code == 400 and "claude.ai" in refused.json()["error_description"]
    assert dev.put("/api/v1/settings/connected-tools/hosts", json={"hosts": []}).status_code == 403
    for bad in ("*.example.com", "https://a.example/path", "a.example\\b", "nodots", "a b.example"):
        assert hosts(client, bad).status_code == 400, bad
    saved = hosts(client, " HTTPS://Claude.ai/ ", "claude.ai", "localhost", "tools.example:8443")
    assert saved.status_code == 200, saved.text
    assert saved.json()["hosts"] == ["claude.ai", "tools.example:8443"]
    assert "settings.mcp_oauth" in [e["action"] for e in client.get("/api/v1/audit").json()]

    assert register(client, "https://claude.ai.evil.example/cb").status_code == 400
    assert register(client, "https://claude.ai:8443/cb").status_code == 400  # another port
    assert register(client, "https://tools.example/cb").status_code == 400
    assert register(client, "https://tools.example:8443/cb").status_code == 201
    client_id = register(client, web, name="Claude").json()["client_id"]
    url = f"{BASE}/api/v1/oauth/authorize"
    shown = dev.get(url, params=ask(client_id, redirect_uri=web)).json()
    assert (shown["returns_to"], shown["stays_here"]) == ("claude.ai", False)

    # No is not sent to a website: it learns nothing and gets no visit to answer.
    no = dev.post(url, json=ask(client_id, redirect_uri=web) | {"allow": False})
    assert no.status_code == 200 and no.json() == {"redirect_to": None}
    assert agree(dev, client_id, redirect_uri=web)["code"].startswith("kiqoac_")

    # Taken off the list: the registered tool can no longer ask.
    assert hosts(client).json()["hosts"] == []
    assert dev.get(url, params=ask(client_id, redirect_uri=web)).status_code == 400
    late = dev.post(url, json=ask(client_id, redirect_uri=web) | {"allow": True})
    assert late.status_code == 400 and "redirect_to" not in late.text


def schemes(client: TestClient, *names: str) -> Any:
    return client.put("/api/v1/settings/connected-tools/schemes", json={"schemes": list(names)})


def test_a_desktop_app_is_one_an_admin_named(client: TestClient, dev: TestClient) -> None:
    seen = client.get("/api/v1/settings/connected-tools").json()
    assert seen["schemes"] == sorted(mcp_oauth.DEFAULT_APP_SCHEMES)
    refused = register(client, "com.example.app:/oauth")
    assert refused.status_code == 400 and "com.example.app" in refused.json()["error_description"]
    assert (
        dev.put("/api/v1/settings/connected-tools/schemes", json={"schemes": []}).status_code == 403
    )
    for bad in ("https", "javascript", "data", "file", "a b", "1app", "x", "app/path", "a" * 40):
        assert schemes(client, bad).status_code == 400, bad
    saved = schemes(client, "Cursor://", "com.example.app:", "cursor")
    assert saved.status_code == 200, saved.text
    assert saved.json()["schemes"] == ["com.example.app", "cursor"]
    assert saved.json()["hosts"] == []
    assert "Desktop tools may return to: cursor, com.example.app" in [
        e["detail"] for e in client.get("/api/v1/audit").json()
    ]
    # Saving the websites keeps the apps, and the other way round.
    assert hosts(client, "claude.ai").json()["schemes"] == ["com.example.app", "cursor"]
    assert schemes(client, "cursor", "com.example.app").json()["hosts"] == ["claude.ai"]

    app = "com.example.app:/oauth"
    client_id = register(client, app, name="Example").json()["client_id"]
    assert register(client, "vscode://cb").status_code == 400  # taken off the list
    url = f"{BASE}/api/v1/oauth/authorize"
    assert dev.get(url, params=ask(client_id, redirect_uri=app)).status_code == 200
    # Taken off the list: the registered tool can no longer ask.
    assert schemes(client).json()["schemes"] == []
    assert dev.get(url, params=ask(client_id, redirect_uri=app)).status_code == 400
    late = dev.post(url, json=ask(client_id, redirect_uri=app) | {"allow": True})
    assert late.status_code == 400 and "redirect_to" not in late.text
    assert register(client).status_code == 201  # this computer always may


def admin_browser(client: TestClient, name: str = "boss") -> TestClient:
    member(client, name, ["shop"])
    in_db(update(User).where(User.username == name).values(role="admin"))
    browser = TestClient(client.app, base_url=BASE)
    login = {"username": name, "password": f"{name}-password"}
    assert browser.post("/api/v1/auth/login", json=login).status_code == 200
    return browser


def yes(browser: TestClient, client_id: str, typed: str | None = None, **proof: str) -> Any:
    body = ask(client_id) | {"allow": True} | ({"password": typed} if typed else {}) | proof
    return browser.post(f"{BASE}/api/v1/oauth/authorize", json=body)


def shown_proof(browser: TestClient, client_id: str) -> str:
    return str(browser.get(f"{BASE}/api/v1/oauth/authorize", params=ask(client_id)).json()["proof"])


def test_an_admin_types_their_password_again_to_agree(client: TestClient) -> None:
    boss = admin_browser(client)
    client_id = register(client).json()["client_id"]
    assert shown_proof(boss, client_id) == "password"
    assert yes(boss, client_id).status_code == 400  # one click is not enough
    wrong = yes(boss, client_id, "not-it")
    assert wrong.status_code == 400 and "not-it" not in wrong.text
    assert in_db(select(OAuthCode)) == []
    assert "not-it" not in client.get("/api/v1/audit").text
    assert yes(boss, client_id, "boss-password").status_code == 200
    assert len(in_db(select(OAuthCode))) == 1
    # Saying no needs nothing.
    no = boss.post(f"{BASE}/api/v1/oauth/authorize", json=ask(client_id) | {"allow": False})
    assert no.status_code == 200

    for _ in range(5):
        assert yes(boss, client_id, "guess").status_code == 400
    assert yes(boss, client_id, "boss-password").status_code == 429


def test_the_built_in_admin_types_the_master_key_again(client: TestClient) -> None:
    browser = TestClient(client.app, base_url=BASE)
    login = {"username": "admin", "password": MASTER_KEY}
    assert browser.post("/api/v1/auth/login", json=login).status_code == 200
    client_id = register(client).json()["client_id"]
    assert shown_proof(browser, client_id) == "master_key"
    assert yes(browser, client_id).status_code == 400
    assert yes(browser, client_id, "wrong-key").status_code == 400
    assert in_db(select(OAuthCode)) == []
    assert yes(browser, client_id, MASTER_KEY).status_code == 200
    assert MASTER_KEY not in client.get("/api/v1/audit").text
    # A call that carries the master key itself has shown it already.
    assert shown_proof(
        TestClient(client.app, base_url=BASE, headers=client.headers), client_id
    ) == ("none")


def test_an_admin_with_two_factor_gives_a_code(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    step = [60_000_000]
    monkeypatch.setattr(two_factor, "current_step", lambda: step[0])
    boss = admin_browser(client)
    setup = boss.post(f"{BASE}/api/v1/me/two-factor/setup", json={"password": "boss-password"})
    secret = setup.json()["secret"]
    first = two_factor.code_at(secret, step[0])
    assert (
        boss.post(f"{BASE}/api/v1/me/two-factor/confirm", json={"code": first}).status_code == 200
    )
    step[0] += 2
    client_id = register(client).json()["client_id"]
    assert shown_proof(boss, client_id) == "code"
    assert yes(boss, client_id, "boss-password").status_code == 400  # the code, not this
    wrong = next(c for c in ("000000", "111111") if c != two_factor.code_at(secret, step[0]))
    assert yes(boss, client_id, code=wrong).status_code == 400
    assert in_db(select(OAuthCode)) == []
    code = two_factor.code_at(secret, step[0])
    assert yes(boss, client_id, code=code).status_code == 200
    assert yes(boss, client_id, code=code).status_code == 400  # each code works once


def test_an_admin_without_a_password_here_cannot_allow_a_tool(client: TestClient) -> None:
    boss = admin_browser(client)
    in_db(
        update(User)
        .where(User.username == "boss")
        .values(password_hash=None, auth_provider="google")
    )
    client_id = register(client).json()["client_id"]
    assert shown_proof(boss, client_id) == "refused"
    # Signed in a moment ago, with or without something typed: there is nothing to prove with.
    for typed in (None, "boss-password", MASTER_KEY):
        answer = yes(boss, client_id, typed) if typed else yes(boss, client_id)
        assert answer.status_code == 403, answer.text
        assert "An admin with a password, or the master key, can" in answer.json()["detail"]
    assert in_db(select(OAuthCode)) == []
    # No is still theirs to say, and somebody who is not an admin is asked for nothing.
    url = f"{BASE}/api/v1/oauth/authorize"
    assert boss.post(url, json=ask(client_id) | {"allow": False}).status_code == 200
    in_db(update(User).where(User.username == "boss").values(role="user"))
    assert shown_proof(boss, client_id) == "none"


def test_admins_see_and_remove_everyones_connected_tools(
    client: TestClient, dev: TestClient
) -> None:
    _, got = connected(client, dev)
    assert dev.get("/api/v1/settings/connected-tools").status_code == 403
    program = with_token(client, new_token(dev)["token"])
    assert program.get("/api/v1/settings/connected-tools").status_code == 403
    seen = client.get("/api/v1/settings/connected-tools").json()
    assert seen["enabled"] is True and seen["hosts"] == []
    (tool,) = seen["connections"]
    assert (tool["username"], tool["client_name"], tool["returns_to"]) == (
        "dev",
        "Claude Code",
        "this computer",
    )
    assert tool["created_at"] and "last_used_at" in tool
    assert got["access_token"] not in str(seen) and got["refresh_token"] not in str(seen)

    assert dev.delete(f"/api/v1/settings/connected-tools/{tool['id']}").status_code == 403
    assert hello(client, got["access_token"]) == 200
    assert client.delete("/api/v1/settings/connected-tools/nope").status_code == 404
    assert client.delete(f"/api/v1/settings/connected-tools/{tool['id']}").status_code == 204
    assert hello(client, got["access_token"]) == 401
    ended = [e for e in client.get("/api/v1/audit").json() if e["action"] == "auth.oauth.revoke"]
    assert (ended[0]["username"], ended[0]["target"]) == ("admin", "tool/Claude Code")
    assert "connected by dev" in ended[0]["detail"]


def test_what_kubeiq_says_about_itself_is_never_cached(client: TestClient) -> None:
    """The answers name KubeiQ by the address of the request (X-Forwarded-Host too), so a cache
    in between must not keep one caller's answer for the next."""
    outside = stranger(client)
    for path in (
        "/api/v1/oauth/resource",
        "/.well-known/oauth-protected-resource",
        "/.well-known/oauth-authorization-server",
        "/api/v1/oauth/.well-known/oauth-authorization-server",
    ):
        mine = outside.get(path, headers={"X-Forwarded-Host": "evil.example"})
        assert mine.headers["cache-control"] == "no-store", path
        assert "evil.example" not in outside.get(path).text
