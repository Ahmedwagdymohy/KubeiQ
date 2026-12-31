"""Personal API tokens: they act as their user, only read, and stop working with the user."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from kubeiq.auth import tokens
from kubeiq.core.config import get_settings
from kubeiq.db.models import ApiToken
from kubeiq.db.session import get_sessionmaker
from kubeiq.security.redaction import MASK, redact
from tests.conftest import MASTER_KEY
from tests.test_settings import KUBECONFIG

CLUSTER = "upload:staging/staging"
# POST routes a token may call: they read the cluster and change nothing in it.
OPEN_TO_TOKENS = {"/api/v1/investigations", "/api/v1/mcp"}
# OAuth for the MCP endpoint (ADR 0054). A personal token gets nothing from them: registering
# gives nothing without a person's consent, and the others need a code or the token to end.
OAUTH_DOORS = {"/api/v1/oauth/register", "/api/v1/oauth/token", "/api/v1/oauth/revoke"}


@pytest.fixture(autouse=True)
def _fresh_records() -> None:
    tokens._recorded.clear()


def sign_in(client: TestClient, username: str, password: str) -> TestClient:
    browser = TestClient(client.app)
    response = browser.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return browser


def member(client: TestClient, name: str, namespaces: list[str], role: str = "viewer") -> str:
    """A user with the cluster's ``namespaces`` through the one project. Returns the user's id."""
    body = {"username": name, "password": f"{name}-password"}
    user_id = str(client.post("/api/v1/users", json=body).json()["id"])
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    scopes = [{"cluster_id": CLUSTER, "namespaces": namespaces}]
    members = [{"user_id": user_id, "role": role}]
    project = {"name": "Shop", "scopes": scopes, "members": members}
    existing = client.get("/api/v1/projects").json()
    if existing:
        client.put(f"/api/v1/projects/{existing[0]['id']}", json=project)
    else:
        assert client.post("/api/v1/projects", json=project).status_code == 201
    return user_id


def new_token(browser: TestClient, name: str = "laptop", **body: Any) -> dict[str, Any]:
    response = browser.post("/api/v1/me/tokens", json={"name": name, **body})
    assert response.status_code == 201, response.text
    return dict(response.json())


def with_token(client: TestClient, value: str) -> TestClient:
    return TestClient(client.app, headers={"Authorization": f"Bearer {value}"})


def test_a_token_is_shown_once_and_stored_as_a_hash(client: TestClient) -> None:
    member(client, "dev", ["shop"])
    dev = sign_in(client, "dev", "dev-password")
    created = new_token(dev)
    value = created["token"]
    assert value.startswith("kiqpat_") and len(value) == 50
    assert created["hint"] == f"kiqpat_...{value[-4:]}"
    expires = datetime.fromisoformat(created["expires_at"])
    assert timedelta(days=89) < expires - datetime.now(UTC) <= timedelta(days=90)  # the default

    listed = dev.get("/api/v1/me/tokens")
    assert value not in listed.text and listed.json()[0]["last_used_at"] is None

    async def stored() -> ApiToken:
        async with get_sessionmaker()() as session:
            return (await session.scalars(select(ApiToken))).one()

    row = asyncio.run(stored())
    assert value not in {row.token_hash, row.name, row.hint}
    assert (row.org_id, row.scope) == ("default", "read")
    assert redact(f"KUBEIQ={value}") == f"KUBEIQ={MASK}"  # never reaches a model or a log view


def test_a_token_acts_as_its_user_as_they_are_now(client: TestClient) -> None:
    member(client, "dev", ["shop"])
    dev = sign_in(client, "dev", "dev-password")
    script = with_token(client, new_token(dev)["token"])

    assert script.get("/api/v1/auth/me").json()["username"] == "dev"
    assert [c["id"] for c in script.get("/api/v1/clusters?check=false").json()] == [CLUSTER]
    assert script.get(f"/api/v1/clusters/{CLUSTER}/namespaces").json() == ["shop"]
    other = f"/api/v1/manager/logs?cluster_id={CLUSTER}&namespace=other&pod=x"
    assert script.get(other).status_code == 403
    assert script.get(f"/api/v1/map?cluster_id={CLUSTER}").status_code == 403
    assert dev.get("/api/v1/me/tokens").json()[0]["last_used_at"] is not None

    project = client.get("/api/v1/projects").json()[0]
    client.put(f"/api/v1/projects/{project['id']}", json={"name": "Shop", "scopes": []})
    assert script.get("/api/v1/clusters?check=false").json() == []


def test_tokens_stop_working(client: TestClient) -> None:
    user_id = member(client, "dev", ["shop"])
    dev = sign_in(client, "dev", "dev-password")
    revoked, expired, reset, removed = (new_token(dev, n) for n in ("a", "b", "c", "d"))

    def works(token: dict[str, Any]) -> bool:
        response = with_token(client, token["token"]).get("/api/v1/auth/me")
        if response.status_code == 401:
            assert response.headers["www-authenticate"] == "Bearer"
        return response.status_code == 200

    assert all(works(t) for t in (revoked, expired, reset, removed))
    assert dev.delete(f"/api/v1/me/tokens/{revoked['id']}").status_code == 204
    assert not works(revoked)

    async def expire() -> None:
        async with get_sessionmaker()() as session:
            past = datetime.now(UTC) - timedelta(seconds=1)
            change = update(ApiToken).where(ApiToken.id == expired["id"])
            await session.execute(change.values(expires_at=past))
            await session.commit()

    asyncio.run(expire())
    assert not works(expired)
    assert {t["name"]: t["expired"] for t in dev.get("/api/v1/me/tokens").json()}["b"] is True

    password = client.patch(f"/api/v1/users/{user_id}", json={"reset_password": True}).json()
    assert not works(reset)  # a reset cuts off everything the account had

    dev = sign_in(client, "dev", password["password"])
    last = new_token(dev, "last")
    assert works(last)
    client.delete(f"/api/v1/users/{user_id}")
    assert not works(last)
    assert not works({"token": "kiqpat_" + "x" * 43})


def test_no_write_route_is_open_to_tokens(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rule lives in one place, so a route added tomorrow is closed too: this walks them all,
    with an admin's token."""
    monkeypatch.setattr(get_settings(), "mcp_oauth", True)  # off by default: its doors too
    admin = with_token(client, new_token(client, "admin-token")["token"])
    schema = client.get("/openapi.json").json()["paths"]
    public = (
        "/api/v1/auth/login",
        "/api/v1/auth/login/code",
        "/api/v1/auth/logout",
        "/api/v1/auth/sso/saml/acs",  # an identity provider's answer (ee/), checked on its own
        "/api/v1/auth/sso/ldap/login",
        "/api/v1/connect",
    )
    checked = 0
    for path, methods in schema.items():
        for method in methods:
            if method == "get" or path in OPEN_TO_TOKENS:
                continue
            if path == "/api/v1/alerts/{source_id}":  # takes an alert source's secret, no token
                assert admin.post("/api/v1/alerts/x", json={}).status_code == 401
                continue
            if path.startswith(("/api/v1/chat/slack/", "/api/v1/chat/teams/")):
                # Take Slack's or Teams' own signature, no token (ADR 0047).
                assert admin.post(path, json={}).status_code == 401
                continue
            if path == "/api/v1/agent/register":  # takes an agent's install code, no token
                assert admin.post(path, json={}).status_code == 401
                continue
            if path in OAUTH_DOORS:  # take a one-time code or the token itself, whoever asks
                assert admin.post(path, data={}).status_code in (400, 422, 200), path
                continue
            if path == "/api/v1/shared-report":  # takes a link's token, whoever asks
                assert admin.post(path, json={"token": "x"}).status_code == 404
                continue
            if path in public and "code_id" not in path:
                if path != "/api/v1/connect":
                    continue
            url = path.replace("{", "").replace("}", "")
            response = admin.request(method, url, json={})
            if path == "/api/v1/connect" and response.status_code != 403:
                continue  # connect.sh posts here with its one-time code, not as a user
            assert response.status_code == 403, f"{method} {path}: {response.status_code}"
            assert "API tokens" in response.json()["detail"]
            checked += 1
    assert checked > 35


def test_only_known_routes_are_marked_as_reads(client: TestClient) -> None:
    def routes(items: Any) -> Any:
        for item in items:
            if isinstance(item, APIRoute):
                yield item
            else:
                inner = getattr(item, "original_router", None) or getattr(item, "router", None)
                yield from routes(getattr(inner or item, "routes", None) or [])

    marked = {
        route.endpoint.__name__
        for route in routes(client.app.routes)  # type: ignore[attr-defined]
        if getattr(route.endpoint, "__kubeiq_token_may_call__", False)
    }
    assert marked == {"start_investigation", "mcp"}


def test_admin_tokens_cannot_administer(client: TestClient) -> None:
    admin = with_token(client, new_token(client)["token"])
    for path in ("users", "audit", "settings/ai", "settings/kubeconfigs", "projects", "me/tokens"):
        assert client.get(f"/api/v1/{path}").status_code == 200, path
        response = admin.get(f"/api/v1/{path}")
        assert response.status_code == 403, path
        assert response.json()["detail"].startswith("API tokens cannot do this")


def test_cluster_changes_are_refused_and_recorded(client: TestClient) -> None:
    member(client, "ed", ["shop"], role="editor")
    client.put("/api/v1/settings/changes", json={"enabled": True})
    script = with_token(client, new_token(sign_in(client, "ed", "ed-password"))["token"])
    action = {
        "cluster_id": CLUSTER,
        "action": "delete",
        "version": "v1",
        "resource": "pods",
        "namespace": "shop",
        "name": "web",
    }
    for _ in range(3):
        assert script.post("/api/v1/manager/actions", json=action).status_code == 403
    # A GET that opens a shell in the pod is a change too: stopped by the access check itself.
    files = {"cluster_id": CLUSTER, "namespace": "shop", "pod": "web", "container": "app"}
    assert script.get("/api/v1/manager/files", params=files).status_code == 403
    download = files | {"path": "/etc/passwd"}
    assert script.get("/api/v1/manager/files/download", params=download).status_code == 403

    entries = client.get("/api/v1/audit").json()
    refused = [e for e in entries if e["action"] == "auth.token.refused"]
    assert len(refused) == 1  # once an hour, not once per try
    assert (refused[0]["username"], refused[0]["ok"]) == ("ed", False)
    assert refused[0]["target"] == "POST /api/v1/manager/actions"


def test_tokens_do_not_work_as_a_cookie_and_sessions_not_as_a_token(client: TestClient) -> None:
    value = new_token(client)["token"]
    browser = TestClient(client.app, cookies={"kubeiq_session": value})
    assert browser.get("/api/v1/auth/me").status_code == 401
    session = sign_in(client, "admin", MASTER_KEY).cookies["kubeiq_session"]
    assert with_token(client, session).get("/api/v1/auth/me").status_code == 401


def test_people_manage_only_their_own_tokens(client: TestClient) -> None:
    member(client, "dev", ["shop"])
    dev = sign_in(client, "dev", "dev-password")
    mine = new_token(client, "admin-token")
    assert dev.get("/api/v1/me/tokens").json() == []
    assert dev.delete(f"/api/v1/me/tokens/{mine['id']}").status_code == 404
    assert client.get("/api/v1/me/tokens").json()[0]["name"] == "admin-token"
    # The same built-in admin, signed in with a browser.
    assert len(sign_in(client, "admin", MASTER_KEY).get("/api/v1/me/tokens").json()) == 1


def test_names_expiry_and_limits(client: TestClient) -> None:
    assert new_token(client, "forever", expires_days=None)["expires_at"] is None
    post = client.post
    assert post("/api/v1/me/tokens", json={"name": "forever"}).status_code == 409
    for body in ({"name": ""}, {"name": "<b>"}, {"name": "x", "expires_days": 0}, {}):
        assert post("/api/v1/me/tokens", json=body).status_code == 422
    assert post("/api/v1/me/tokens", json={"name": "x", "expires_days": 366}).status_code == 422
    for i in range(tokens.MAX_PER_USER - 1):
        new_token(client, f"t{i}")
    full = post("/api/v1/me/tokens", json={"name": "one-more"})
    assert full.status_code == 409 and "Revoke one first" in full.json()["detail"]


def test_creating_and_revoking_are_audited_without_the_token(client: TestClient) -> None:
    created = new_token(client, expires_days=30)
    client.delete(f"/api/v1/me/tokens/{created['id']}")
    response = client.get("/api/v1/audit")
    assert created["token"] not in response.text
    entries = {e["action"]: e for e in response.json()}
    assert entries["auth.token.create"]["target"] == "token/laptop"
    assert created["token"][-4:] in entries["auth.token.create"]["detail"]
    assert entries["auth.token.revoke"]["username"] == "admin"


def test_a_workspace_reset_removes_tokens(client: TestClient) -> None:
    script = with_token(client, new_token(client)["token"])
    done = client.post("/api/v1/settings/danger/reset", json={"confirm": "reset workspace"})
    assert done.status_code == 204, done.text
    assert script.get("/api/v1/auth/me").status_code == 401
