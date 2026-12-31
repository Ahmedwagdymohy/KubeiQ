"""The origin ``null`` (review B, M6): never an allowed origin, never answered with credentials,
and answered at all only for the Headlamp plugin's token reads when an admin turned that on."""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from kubeiq.api.null_origin import PATHS
from kubeiq.api.v1.mcp import origin_ok
from kubeiq.core import config
from kubeiq.core.config import Settings
from kubeiq.main import create_app
from kubeiq.products.manager.terminal import origin_allowed
from tests.conftest import AUTH
from tests.test_api_tokens import new_token

NULL = {"Origin": "null"}
ALLOW_ORIGIN, ALLOW_CREDENTIALS = "access-control-allow-origin", "access-control-allow-credentials"


@pytest.mark.parametrize(
    "value", ["null", "http://localhost:3000,null", '["NULL"]', "*", "https://*.example.com"]
)
def test_null_and_wildcards_are_refused_as_origins(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("KUBEIQ_CORS_ORIGINS", value)
    with pytest.raises(ValidationError, match="KUBEIQ_CORS_ORIGINS cannot hold"):
        Settings(_env_file=None)


def test_the_terminal_and_mcp_refuse_null_whatever_the_settings_say(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Even a list that somehow held it (set in code, an older value) lets nobody in.
    loose = Settings.model_construct(cors_origins=["null", "http://localhost:3000"])
    for module in ("kubeiq.products.manager.terminal", "kubeiq.api.v1.mcp"):
        monkeypatch.setattr(f"{module}.get_settings", lambda: loose)
    assert not origin_allowed("null", "kubeiq.example.com")
    assert not origin_allowed("null", "null")
    assert not origin_ok("null")
    assert origin_ok("http://localhost:3000")


def _token(client: TestClient) -> dict[str, str]:
    return {"Authorization": f"Bearer {new_token(client)['token']}"}


def _preflight(client: TestClient, path: str, method: str = "GET") -> dict[str, str]:
    asked = {
        "Access-Control-Request-Method": method,
        "Access-Control-Request-Headers": "authorization",
    }
    return dict(client.options(path, headers=NULL | asked).headers)


def test_null_gets_no_answer_by_default(client: TestClient) -> None:
    token = _token(client)
    page = TestClient(client.app)
    for path in sorted(PATHS):
        assert ALLOW_ORIGIN not in page.get(path, headers=NULL | token).headers
        assert ALLOW_ORIGIN not in _preflight(page, path)
    signed_in = client.get("/api/v1/auth/me", headers=NULL)  # the master key, as a cookie would be
    assert ALLOW_ORIGIN not in signed_in.headers


@pytest.fixture
def desktop(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """The same install with KUBEIQ_HEADLAMP_DESKTOP on."""
    monkeypatch.setenv("KUBEIQ_HEADLAMP_DESKTOP", "true")
    config.get_settings.cache_clear()
    with TestClient(create_app(), headers=AUTH) as app:
        yield app
    config.get_settings.cache_clear()


def test_desktop_answers_the_plugins_token_reads_without_credentials(desktop: TestClient) -> None:
    token = _token(desktop)
    page = TestClient(desktop.app)
    me = page.get("/api/v1/auth/me", headers=NULL | token)
    assert me.status_code == 200
    assert me.headers[ALLOW_ORIGIN] == "null"
    assert ALLOW_CREDENTIALS not in me.headers
    for path in sorted(PATHS):
        allowed = _preflight(page, path)
        assert allowed[ALLOW_ORIGIN] == "null"
        assert allowed["access-control-allow-methods"] == "GET"
        assert ALLOW_CREDENTIALS not in allowed
        assert ALLOW_ORIGIN not in _preflight(page, path, "POST")


def test_desktop_answers_nothing_else(desktop: TestClient) -> None:
    token = _token(desktop)
    page = TestClient(desktop.app)

    def unanswered(headers: Any) -> bool:
        # Without this header a browser gives the page nothing, whatever else is there.
        return ALLOW_ORIGIN not in headers

    # A cookie, with or without a token: never.
    cookie = {"Cookie": "kubeiq_session=anything"}
    assert unanswered(page.get("/api/v1/auth/me", headers=NULL | cookie).headers)
    assert unanswered(page.get("/api/v1/auth/me", headers=NULL | cookie | token).headers)
    # No token, or something that is not a personal token (the master key).
    assert unanswered(page.get("/api/v1/auth/me", headers=NULL).headers)
    assert unanswered(desktop.get("/api/v1/auth/me", headers=NULL).headers)
    # Other routes, other methods, and the MCP endpoint.
    assert unanswered(page.get("/api/v1/users", headers=NULL | token).headers)
    assert unanswered(page.get("/api/v1/clusters/x/namespaces", headers=NULL | token).headers)
    assert unanswered(page.post("/api/v1/clusters", headers=NULL | token, json={}).headers)
    assert ALLOW_ORIGIN not in _preflight(page, "/api/v1/mcp", "POST")
    assert ALLOW_ORIGIN not in _preflight(page, "/api/v1/users")
    mcp = page.post("/api/v1/mcp", headers=NULL | token, json={})
    assert mcp.status_code == 403 and unanswered(mcp.headers)
    # A page with an address is not affected: only the configured ones, as before.
    assert unanswered(
        page.get("/api/v1/auth/me", headers={"Origin": "https://evil.example"} | token).headers
    )
    own = page.get("/api/v1/auth/me", headers={"Origin": "http://localhost:3000"} | token)
    assert own.headers[ALLOW_ORIGIN] == "http://localhost:3000"
