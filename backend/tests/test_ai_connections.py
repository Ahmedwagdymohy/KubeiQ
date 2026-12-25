"""AI model connections: add, test, edit, remove, choose; keys never come back; upgrading keeps
the model that was saved."""

import asyncio
import http.server
import json
import socket
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from fastapi.testclient import TestClient
from loguru import logger
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import create_async_engine

from kubeiq.agent.connection import Connection, Task
from kubeiq.agent.llm import LiteLLMClient, LLMError, check_endpoint
from kubeiq.core.config import Settings, get_settings
from kubeiq.db.migrate import alembic_config
from kubeiq.db.models import AIConnection
from kubeiq.db.session import get_sessionmaker
from kubeiq.settings import crypto
from kubeiq.settings.crypto import encrypt
from tests.database import database_url
from tests.fake_models import FakeModels, error, models
from tests.test_api_tokens import member, new_token, sign_in, with_token

__all__ = ["models"]  # the fixture

AI = "/api/v1/settings/ai"
ROWS = f"{AI}/connections"
KEY = "hunter2-not-a-known-form-9876"  # masking by form would miss it
MAIN = {"name": "Main", "provider": "anthropic", "model": "claude-sonnet-5-5", "api_key": KEY}
LOCAL = {
    "name": "Local",
    "provider": "ollama",
    "model": "llama3.1",
    "api_base": "http://127.0.0.1:11434",
}


def add(client: TestClient, body: dict[str, Any]) -> dict[str, Any]:
    response = client.post(ROWS, json=body)
    assert response.status_code == 201, response.text
    return dict(next(c for c in response.json()["connections"] if c["name"] == body["name"]))


@pytest.fixture
def logs() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level="TRACE")
    yield lines
    logger.remove(sink)


# Adding and choosing


def test_the_environment_model_works_without_any_setting(client: TestClient) -> None:
    ai = client.get(AI).json()
    assert ai["active_model"] == "openai/env-model" and ai["default_id"] == "environment"
    assert [c["id"] for c in ai["connections"]] == ["environment"]
    # Another connection next to it changes nothing until an admin says so.
    main = add(client, MAIN)
    assert client.get(AI).json()["active_model"] == "openai/env-model"
    chosen = client.put(AI, json={"default_id": main["id"]}).json()
    assert chosen["active_model"] == "anthropic/claude-sonnet-5-5"


def test_the_first_connection_becomes_the_default(client: TestClient) -> None:
    get_settings().llm_model = None  # nothing in the environment
    main = add(client, MAIN)
    add(client, LOCAL)
    ai = client.get(AI).json()
    assert ai["default_id"] == main["id"] and len(ai["connections"]) == 2


def test_each_kind_of_work_has_its_connection(client: TestClient) -> None:
    main, local = add(client, MAIN), add(client, LOCAL)
    ai = client.put(AI, json={"default_id": main["id"], "simple_id": local["id"]}).json()
    assert ai["active_model"] == "anthropic/claude-sonnet-5-5"
    assert ai["simple_model"] == "ollama/llama3.1"
    # Removing it hands its work back to the default.
    ai = client.delete(f"{ROWS}/{local['id']}").json()
    assert ai["simple_id"] is None and ai["simple_model"] == "anthropic/claude-sonnet-5-5"


def test_the_default_cannot_be_removed_while_others_are_there(client: TestClient) -> None:
    main = add(client, MAIN)
    client.put(AI, json={"default_id": main["id"]})
    refused = client.delete(f"{ROWS}/{main['id']}")
    assert refused.status_code == 422 and "another default" in refused.json()["detail"]
    client.put(AI, json={"default_id": "environment"})
    assert client.delete(f"{ROWS}/{main['id']}").status_code == 200


def test_turning_ai_off_turns_every_connection_off(client: TestClient) -> None:
    off = client.put(AI, json={"enabled": False}).json()
    assert off["active_model"] is None and off["simple_model"] is None
    assert client.get("/api/v1/ai/status").json() == {"enabled": False}


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"provider": "nope"}, "Unknown provider"),
        ({"provider": "custom"}, "Enter the endpoint"),
        ({"name": "main"}, "already a connection named"),
        ({"api_base": "https://user:pw@example.com"}, "plain address"),
        ({"api_base": "http://127.0.0.1/admin?x="}, "plain address"),
        ({"api_base": "file:///etc/passwd"}, "must start with"),
        ({"api_base": "http://169.254.169.254/latest"}, "not an address"),
        ({"api_base": "http://[fd00:ec2::254]"}, "not an address"),
        ({"api_base": "http://[::ffff:169.254.169.254]"}, "not an address"),
    ],
)
def test_what_cannot_be_saved(client: TestClient, change: dict[str, Any], reason: str) -> None:
    add(client, MAIN)
    body = {"name": "Other", "provider": "openai", "model": "m", **change}
    response = client.post(ROWS, json=body)
    assert response.status_code == 422 and reason in response.json()["detail"]


def test_an_old_form_is_refused_not_ignored(client: TestClient) -> None:
    old = {"provider": "openai", "model": "gpt-4.1", "api_key": KEY}
    response = client.put(AI, json=old)
    assert response.status_code == 422
    assert KEY not in response.text


def test_choices_must_exist(client: TestClient) -> None:
    assert client.put(AI, json={"simple_id": "gone"}).status_code == 422
    assert client.put(f"{ROWS}/gone", json=MAIN).status_code == 404
    assert client.delete(f"{ROWS}/environment").status_code == 404
    assert client.post(f"{ROWS}/gone/test").status_code == 404


# Keys


def test_a_key_never_comes_back(client: TestClient, models: FakeModels, logs: list[str]) -> None:
    main = add(client, MAIN)
    assert main["api_key_set"] is True and main["api_key_hint"] == "9876"
    client.put(AI, json={"default_id": main["id"]})
    # A provider that repeats the key it refused, as text and inside an address.
    models.answers["anthropic/claude-sonnet-5-5"] = error(
        "AuthenticationError", f"bad key {KEY} at https://x/?key={KEY}"
    )
    test = client.post(f"{ROWS}/{main['id']}/test")
    assert test.json()["ok"] is False and "did not accept the key" in test.json()["message"]
    assert models.calls[-1]["api_key"] == KEY  # it is sent to the provider, and only there
    body = {**MAIN, "name": ""}
    seen = [
        test.text,
        client.get(AI).text,
        client.get(f"{AI}/usage").text,
        client.get("/api/v1/audit").text,
        client.post(ROWS, json=body).text,  # a refused form is not repeated either
        client.post(ROWS, json={**MAIN, "extra": KEY}).text,
        client.post(f"{ROWS}/test", json={**MAIN, "model": None}).text,
        "".join(logs),
    ]
    assert not [text for text in seen if KEY in text or "hunter2" in text]

    async def stored() -> str | None:
        async with get_sessionmaker()() as session:
            return await session.scalar(select(AIConnection.api_key))

    assert KEY not in (asyncio.run(stored()) or KEY)


def test_a_short_key_has_no_hint(client: TestClient) -> None:
    short = add(client, {**MAIN, "api_key": "abcd"})
    assert short["api_key_set"] is True and short["api_key_hint"] is None


def test_a_key_is_kept_when_omitted_and_removed_when_empty(client: TestClient) -> None:
    main = add(client, MAIN)
    path = f"{ROWS}/{main['id']}"
    without = {k: v for k, v in MAIN.items() if k != "api_key"}

    def after(body: dict[str, Any]) -> bool:
        rows = client.put(path, json=body).json()["connections"]
        return bool(next(c for c in rows if c["id"] == main["id"])["api_key_set"])

    assert after({**without, "name": "Renamed", "model": "claude-opus-4-1"}) is True
    assert after({**without, "api_key": ""}) is False


def test_a_saved_key_does_not_follow_a_new_address(client: TestClient, models: FakeModels) -> None:
    """Otherwise anyone who may edit a connection could read its key with a server of theirs."""
    proxy = {**MAIN, "provider": "custom", "api_base": "http://127.0.0.1:4000"}
    row = add(client, proxy)
    without = {k: v for k, v in proxy.items() if k != "api_key"}
    moved = {**without, "api_base": "http://127.0.0.1:9999"}
    refused = client.put(f"{ROWS}/{row['id']}", json=moved)
    assert refused.status_code == 422 and "Enter the key again" in refused.json()["detail"]
    test = client.post(f"{ROWS}/test", json={**moved, "id": row["id"]}).json()
    assert test["ok"] is False and "Enter the key again" in test["message"]
    assert models.calls == []
    assert (
        client.put(f"{ROWS}/{row['id']}", json={**moved, "api_key": "new-key"}).status_code == 200
    )


async def test_the_servers_own_key_stays_away_from_typed_endpoints(models: FakeModels) -> None:
    """LiteLLM would send OPENAI_API_KEY to any endpoint that has no key of its own."""

    async def call(connection: Connection) -> Any:
        await LiteLLMClient(Settings(), connection, Task.TEST).complete([])
        return models.calls[-1].get("api_key")

    vllm = Connection("a", "vLLM", "openai/llama", api_base="http://127.0.0.1:8000/v1")
    assert await call(vllm) == "none"
    assert await call(Connection("b", "OpenAI", "openai/gpt-4.1")) is None  # its own address
    env = Connection("environment", "Env", "openai/x", api_base="http://127.0.0.1:1", saved=False)
    assert await call(env) is None and "client" not in models.calls[-1]


def test_one_lost_key_does_not_break_the_others(client: TestClient, models: FakeModels) -> None:
    main, local = add(client, MAIN), add(client, LOCAL)

    async def lose() -> None:
        async with get_sessionmaker()() as session:
            row = await session.get(AIConnection, main["id"])
            assert row is not None
            row.api_key = "not-ours"
            await session.commit()

    asyncio.run(lose())
    ai = client.put(AI, json={"default_id": local["id"]}).json()
    broken = next(c for c in ai["connections"] if c["id"] == main["id"])
    assert "cannot be decrypted" in broken["problem"] and broken["api_key_set"] is True
    assert client.post(f"{ROWS}/{local['id']}/test").json()["ok"] is True
    assert "cannot be decrypted" in client.post(f"{ROWS}/{main['id']}/test").json()["message"]


# Testing a connection


def test_testing_the_form_before_saving(client: TestClient, models: FakeModels) -> None:
    result = client.post(f"{ROWS}/test", json=MAIN).json()
    assert result["ok"] is True and result["model"] == "anthropic/claude-sonnet-5-5"
    assert [c["id"] for c in client.get(AI).json()["connections"]] == ["environment"]
    row = add(client, MAIN)
    kept = {k: v for k, v in MAIN.items() if k != "api_key"}
    assert client.post(f"{ROWS}/test", json={**kept, "id": row["id"]}).json()["ok"] is True
    assert models.calls[-1]["api_key"] == KEY
    assert client.post(f"{ROWS}/environment/test").json()["model"] == "openai/env-model"
    tasks = {t["task"]: t["calls"] for t in client.get(f"{AI}/usage").json()["tasks"]}
    assert tasks == {"test": 3}


# Access


def test_only_admins_in_person(client: TestClient) -> None:
    row = add(client, MAIN)
    member(client, "vera", [])
    admin_token = with_token(client, new_token(client)["token"])
    for who in (sign_in(client, "vera", "vera-password"), admin_token, TestClient(client.app)):
        expected = 401 if who.headers.get("authorization") is None and not who.cookies else 403
        for method, path, body in (
            ("GET", AI, None),
            ("GET", f"{AI}/usage", None),
            ("PUT", AI, {}),
            ("POST", ROWS, MAIN),
            ("POST", f"{ROWS}/test", MAIN),
            ("PUT", f"{ROWS}/{row['id']}", MAIN),
            ("POST", f"{ROWS}/{row['id']}/test", None),
            ("DELETE", f"{ROWS}/{row['id']}", None),
        ):
            response = who.request(method, path, json=body)
            assert response.status_code == expected, (method, path)
            assert "claude" not in response.text and "9876" not in response.text


def test_changes_are_in_the_activity_log(client: TestClient) -> None:
    row = add(client, MAIN)
    client.put(f"{ROWS}/{row['id']}", json={**MAIN, "name": "Renamed"})
    client.put(AI, json={"default_id": row["id"], "daily_tokens": 5, "fallback": True})
    client.put(AI, json={"default_id": "environment"})
    client.delete(f"{ROWS}/{row['id']}")
    log = [
        (e["action"], e["target"], e["detail"])
        for e in client.get("/api/v1/audit").json()
        if e["action"].startswith("settings.ai")
    ]
    assert log == [
        ("settings.ai.connection.remove", "Renamed", None),
        ("settings.ai", None, "default: Server environment"),
        ("settings.ai", None, "default: Renamed, falls back to the default, 5 tokens a day"),
        ("settings.ai.connection.edit", "Renamed", "claude-sonnet-5-5"),
        ("settings.ai.connection.add", "Main", "claude-sonnet-5-5"),
    ]


def test_a_workspace_reset_removes_the_keys_and_keeps_the_count(
    client: TestClient, models: FakeModels
) -> None:
    row = add(client, MAIN)
    client.post(f"{ROWS}/{row['id']}/test")
    client.post("/api/v1/settings/danger/reset", json={"confirm": "reset workspace"})
    ai = client.get(AI).json()
    assert [c["id"] for c in ai["connections"]] == ["environment"]
    assert ai["tokens_today"] == 120


# Endpoints


async def test_endpoints_on_your_own_network_are_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    for host in ("127.0.0.1:11434", "10.0.0.5:8000", "192.168.1.9", "[::1]:11434"):
        await check_endpoint(f"http://{host}")

    def resolve(*_: Any, **__: Any) -> list[Any]:  # a public name for the metadata service
        return [(socket.AF_INET, 1, 6, "", ("169.254.169.254", 80))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    with pytest.raises(LLMError, match="not an address"):
        await check_endpoint("https://models.example.com")


class _Server:
    """A local HTTP server that answers every POST with ``status`` and ``headers``."""

    def __init__(self, status: int, body: bytes = b"", location: str | None = None) -> None:
        self.hits: list[dict[str, str]] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                self.rfile.read(int(self.headers.get("content-length", 0)))
                outer.hits.append(dict(self.headers))
                self.send_response(status)
                if location:
                    self.send_header("location", location)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST  # noqa: N815

            def log_message(self, *args: Any) -> None:
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.mark.parametrize(
    "model", ["openai/x", "ollama/x", "anthropic/x", "gemini/x", "azure/x", "openrouter/x"]
)
async def test_a_redirect_is_not_followed(model: str) -> None:
    """It would carry the key and the prompt to an address nobody checked."""
    inside = _Server(200, b"INTERNAL PAGE")
    for status in (302, 307):
        endpoint = _Server(status, location=inside.url)
        connection = Connection(
            "c", "C", model, api_base=endpoint.url, api_version="2024-10-21", api_key=None
        )
        client = LiteLLMClient(Settings(llm_max_retries=0, llm_timeout=5), connection, Task.TEST)
        with pytest.raises(LLMError) as failed:
            await client.complete([{"role": "user", "content": "hi"}])
        assert len(endpoint.hits) == 1 and inside.hits == []
        assert "INTERNAL" not in str(failed.value)


async def test_a_page_that_is_not_an_ai_endpoint_is_not_shown() -> None:
    page = _Server(200, b"INTERNAL PAGE")
    for model in ("openai/x", "ollama/x", "anthropic/x", "azure/x"):
        connection = Connection("c", "C", model, api_base=page.url, api_version="2024-10-21")
        client = LiteLLMClient(Settings(llm_max_retries=0, llm_timeout=5), connection, Task.TEST)
        with pytest.raises(LLMError) as failed:
            await client.complete([{"role": "user", "content": "hi"}])
        assert "INTERNAL" not in str(failed.value) and "Traceback" not in str(failed.value)


# Upgrading


def _migrate(url: str, revision: str, down: bool = False) -> None:
    async def run() -> None:
        engine = create_async_engine(url)

        def step(connection: Any) -> None:
            config = alembic_config(url)
            config.attributes["connection"] = connection
            (command.downgrade if down else command.upgrade)(config, revision)

        async with engine.begin() as connection:
            await connection.run_sync(step)
        await engine.dispose()

    asyncio.run(run())


def _sql(url: str, statement: str, **values: Any) -> list[Any]:
    async def run() -> list[Any]:
        engine = create_async_engine(url)
        async with engine.begin() as connection:
            result = await connection.execute(text(statement), values)
            rows = list(result.all()) if result.returns_rows else []
        await engine.dispose()
        return rows

    return asyncio.run(run())


OLD = {
    "enabled": True,
    "provider": "custom",
    "model": "my-claude",
    "api_base": "http://127.0.0.1:4000",
    "api_version": None,
    "max_incidents": 7,
    "max_steps": 4,
    "daily_tokens": 5000,
}


@pytest.fixture
def upgraded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Iterator[tuple[TestClient, str]]:
    """An install from before several connections, with ``request.param`` saved, upgraded by
    starting the new version."""
    # The same key file as the app will use, so the old secret is a real one.
    monkeypatch.setenv("KUBEIQ_DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    crypto._fernet.cache_clear()
    url = database_url(tmp_path / "test.db")
    _migrate(url, "0022")
    saved = request.param | {"api_key": encrypt(KEY)}
    _sql(
        url,
        "INSERT INTO app_settings (org_id, key, value, updated_at)"
        " VALUES ('default', 'ai', :value, CURRENT_TIMESTAMP)",
        value=json.dumps(saved),
    )
    _sql(url, "INSERT INTO model_usage VALUES ('default', '2026-12-01', 3, 900, 100)")
    monkeypatch.setattr("tests.conftest.database_url", lambda file: url)
    yield request.getfixturevalue("client"), url


@pytest.mark.parametrize("upgraded", [OLD], indirect=True)
def test_a_saved_model_survives_the_upgrade(
    upgraded: tuple[TestClient, str], models: FakeModels
) -> None:
    client, url = upgraded
    ai = client.get(AI).json()
    # Saved in Settings, so it still wins over the environment's.
    assert ai["active_model"] == ai["simple_model"] == "openai/my-claude"
    assert (ai["max_incidents"], ai["max_steps"], ai["daily_tokens"]) == (7, 4, 5000)
    row = next(c for c in ai["connections"] if c["id"] == ai["default_id"])
    assert (row["name"], row["api_key_hint"]) == ("Custom endpoint", "9876")
    assert client.post(f"{ROWS}/{row['id']}/test").json()["ok"] is True
    assert models.calls[-1]["api_key"] == KEY
    assert models.calls[-1]["api_base"] == "http://127.0.0.1:4000"
    # What the old days cost was never recorded: not known, not free.
    old = _sql(url, "SELECT cost, unpriced_tokens FROM model_usage WHERE day = '2026-12-01'")
    assert [tuple(r) for r in old] == [(0, 1000)]

    _migrate(url, "0022", down=True)
    back = _sql(url, "SELECT value FROM app_settings WHERE key = 'ai'")[0][0]
    back = json.loads(back) if isinstance(back, str) else back
    assert back["model"] == "my-claude" and back["api_key"] and back["daily_tokens"] == 5000
    _migrate(url, "head")


@pytest.mark.parametrize("upgraded", [OLD | {"model": "", "enabled": False}], indirect=True)
def test_an_install_without_a_saved_model_upgrades(upgraded: tuple[TestClient, str]) -> None:
    client, url = upgraded
    ai = client.get(AI).json()
    assert ai["enabled"] is False and ai["active_model"] is None
    assert ai["default_id"] == "environment" and len(ai["connections"]) == 1
    # The key belonged to no model; it does not stay behind unseen.
    assert "api_key" not in str(_sql(url, "SELECT value FROM app_settings WHERE key = 'ai'"))
