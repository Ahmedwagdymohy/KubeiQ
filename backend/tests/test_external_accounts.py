"""What core does for accounts of an identity provider, without any commercial code (ADR 0031)."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from fastapi import APIRouter
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from kubeiq.auth import providers
from kubeiq.core.extensions import Extensions
from kubeiq.core.logging import InterceptHandler
from kubeiq.db.migrate import alembic_config
from kubeiq.db.models import DEFAULT_ORG, ExternalIdentity, GroupMembership, User
from kubeiq.db.session import get_sessionmaker
from kubeiq.main import create_app
from tests.conftest import AUTH
from tests.database import database_url
from tests.test_auth import _sign_in
from tests.test_google_signin import enable as enable_google
from tests.test_google_signin import sign_in as google_sign_in

PASSWORD = "dev-password"  # noqa: S105


def db[T](work: Callable[[AsyncSession], Awaitable[T]]) -> T:
    async def run() -> T:
        async with get_sessionmaker()() as session:
            found = await work(session)
            await session.commit()
            return found

    return asyncio.run(run())


def change(user_id: str, **values: Any) -> None:
    db(lambda session: session.execute(update(User).where(User.id == user_id).values(**values)))


@pytest.fixture
def dev(client: TestClient) -> tuple[str, TestClient]:
    body = {"username": "dev", "password": PASSWORD}
    user_id = client.post("/api/v1/users", json=body).json()["id"]
    return user_id, _sign_in(client, "dev", PASSWORD)


def give(user_id: str, project_id: str, role: str) -> None:
    async def add(session: AsyncSession) -> None:
        session.add(GroupMembership(project_id=project_id, user_id=user_id, role=role))

    db(add)


def project(client: TestClient, *members: tuple[str, str], name: str = "Shop") -> dict[str, Any]:
    body = {
        "name": name,
        "scopes": [{"cluster_id": "c1", "namespaces": ["shop"]}],
        "members": [{"user_id": u, "role": r} for u, r in members],
    }
    made = client.post("/api/v1/projects", json=body)
    assert made.status_code == 201, made.text
    found: dict[str, Any] = made.json()
    return found


# ---------- Access through groups ----------


def test_a_group_opens_its_project_and_nothing_else(
    client: TestClient, dev: tuple[str, TestClient]
) -> None:
    user_id, browser = dev
    shop = project(client)
    path = "/api/v1/manager/list"
    scope = {"cluster_id": "c1", "namespace": "shop", "version": "v1", "resource": "pods"}

    def code(**other: str) -> int:
        return browser.get(path, params=scope | other).status_code

    assert code() == 403
    give(user_id, shop["id"], "viewer")
    opened = browser.get("/api/v1/auth/me").json()["access"]
    assert [(a["cluster_id"], a["namespaces"]) for a in opened] == [("c1", ["shop"])]
    assert code() != 403
    assert code(namespace="kube-system") == 403  # the project's namespace limit holds
    assert code(cluster_id="c2") == 403
    assert browser.get("/api/v1/users").status_code == 403


def test_the_higher_role_counts_and_both_stay_on_record(
    client: TestClient, dev: tuple[str, TestClient]
) -> None:
    user_id, browser = dev
    shop = project(client, (user_id, "viewer"))
    give(user_id, shop["id"], "editor")

    def role() -> str:
        found: str = browser.get("/api/v1/auth/me").json()["projects"][0]["role"]
        return found

    assert role() == "editor"
    seen = next(p for p in client.get("/api/v1/projects").json() if p["id"] == shop["id"])
    assert [m["role"] for m in seen["members"]] == ["viewer"]
    assert [m["role"] for m in seen["group_members"]] == ["editor"]
    db(lambda session: session.execute(update(GroupMembership).values(role="viewer")))
    assert role() == "viewer"


def test_an_admin_through_a_group(client: TestClient, dev: tuple[str, TestClient]) -> None:
    user_id, browser = dev
    change(user_id, group_role="admin")
    assert browser.get("/api/v1/users").status_code == 200
    seen = next(u for u in client.get("/api/v1/users").json()["users"] if u["id"] == user_id)
    assert (seen["role"], seen["group_admin"]) == ("admin", True)
    refused = client.patch(f"/api/v1/users/{user_id}", json={"role": "user"})
    assert refused.status_code == 409
    change(user_id, group_role=None)
    assert browser.get("/api/v1/users").status_code == 403


def test_access_ends_when_the_provider_has_to_vouch_again(
    client: TestClient, dev: tuple[str, TestClient]
) -> None:
    user_id, browser = dev
    made = browser.post("/api/v1/me/tokens", json={"name": "script"}).json()
    script = TestClient(client.app, headers={"Authorization": f"Bearer {made['token']}"})
    later, before = (datetime.now(UTC) + timedelta(hours=h) for h in (1, -1))
    for until, code in ((later, 200), (before, 401), (None, 200)):
        change(user_id, access_until=until)
        assert browser.get("/api/v1/auth/me").status_code == code
        assert script.get("/api/v1/auth/me").status_code == code


# ---------- The way back, with core alone ----------


@pytest.mark.parametrize("group_role", [None, "admin"])
def test_a_new_password_makes_it_a_normal_account(
    client: TestClient, dev: tuple[str, TestClient], group_role: str | None
) -> None:
    """The provider and the license are gone. An admin still gets everyone back in."""
    user_id, browser = dev
    shop = project(client)
    give(user_id, shop["id"], "editor")
    change(
        user_id,
        auth_provider="oidc",
        password_hash=None,
        group_role=group_role,
        access_until=datetime.now(UTC) - timedelta(days=1),
    )

    async def link(session: AsyncSession) -> None:
        session.add(ExternalIdentity(user_id=user_id, issuer="oidc:https://idp", subject="1"))

    db(link)
    assert browser.get("/api/v1/auth/me").status_code == 401
    body = {"username": "dev", "password": PASSWORD}
    assert client.post("/api/v1/auth/login", json=body).status_code == 401

    reset = client.patch(f"/api/v1/users/{user_id}", json={"reset_password": True}).json()
    assert reset["auth_provider"] == "password" and reset["group_admin"] is False
    again = _sign_in(client, "dev", reset["password"])
    me = again.get("/api/v1/auth/me").json()
    assert me["role"] == (group_role or "user")
    assert [p["role"] for p in me["projects"]] == ["editor"]
    left = select(func.count()).select_from(ExternalIdentity)
    assert db(lambda session: session.scalar(left)) == 0


@pytest.mark.parametrize("kind", ["oidc", "saml", "ldap"])
def test_google_never_opens_a_company_account(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    enable_google(client)
    user_id = client.post("/api/v1/users", json={"username": "dev@acme.io"}).json()["id"]
    change(user_id, auth_provider=kind, password_hash=None)
    _, done = google_sign_in(client, monkeypatch, "dev@acme.io")
    assert "error=not_invited" in done.headers["location"]


# ---------- What an extension adds ----------


class Source:
    async def options(self, session: AsyncSession) -> list[providers.SignInOption]:
        return [providers.SignInOption(id="x", label="Acme", path="/auth/x")]

    async def check_password(self, session: AsyncSession, user: User, password: str) -> bool:
        return password == "at-the-directory"  # noqa: S105


@pytest.fixture
def _back_to_core() -> Iterator[None]:
    yield
    providers.use(None)


@pytest.mark.usefixtures("_back_to_core")
def test_an_extension_adds_ways_to_sign_in(client: TestClient) -> None:
    router = APIRouter(prefix="/auth/x")
    router.add_api_route("", lambda: {"ok": True})
    app = create_app(extensions=Extensions(public_routers=[router], sign_in=Source()))
    with TestClient(app, headers=AUTH) as admin:
        anyone = TestClient(app)
        assert anyone.get("/api/v1/auth/x").json() == {"ok": True}
        assert anyone.get("/api/v1/auth/providers").json()["sso"] == [
            {"id": "x", "label": "Acme", "path": "/auth/x", "form": False}
        ]
        body = {"username": "dev", "password": PASSWORD}
        user_id = admin.post("/api/v1/users", json=body).json()["id"]
        browser = _sign_in(admin, "dev", PASSWORD)
        setup = "/api/v1/me/two-factor/setup"
        for kind, given, code in (
            ("ldap", "wrong", 400),
            ("ldap", "at-the-directory", 200),
            ("oidc", "at-the-directory", 400),  # typed nowhere, so nothing to confirm
        ):
            change(user_id, auth_provider=kind, password_hash=None)
            found = browser.post(setup, json={"password": given}).status_code
            assert (found == 200) == (code == 200), (kind, found)


def test_core_alone_offers_nothing_more(client: TestClient) -> None:
    found = TestClient(client.app).get("/api/v1/auth/providers").json()
    assert found == {"google": False, "sso": []}


def test_codes_in_sign_in_addresses_are_not_logged() -> None:
    from loguru import logger

    # Every library logs through the same handler: a thread another test left behind may too.
    lines: list[str] = []
    sink = logger.add(lines.append, format="{message}", filter=lambda r: "/api/v1/" in r["message"])
    try:
        for message in (
            '1.2.3.4 - "GET /api/v1/auth/google/callback?code=the-code&state=s HTTP/1.1" 303',
            'GET http://kubeiq/api/v1/auth/sso/oidc/callback?state=s&code=the-code "HTTP/1.1"',
            '"GET /api/v1/clusters?check=false HTTP/1.1" 200',
        ):
            record = logging.LogRecord("uvicorn.access", 20, __file__, 1, message, None, None)
            InterceptHandler().emit(record)
    finally:
        logger.remove(sink)
    assert "the-code" not in "".join(lines) and lines[0].rstrip().endswith('?... HTTP/1.1" 303')
    assert "check=false" in lines[2]


# ---------- Upgrading ----------


def test_users_survive_the_upgrade_and_the_way_back(tmp_path: Path) -> None:
    url = database_url(tmp_path / "old.db")

    def move(revision: str, statement: str = "SELECT count(*) FROM users") -> Any:
        async def go() -> Any:
            engine = create_async_engine(url)

            def run(connection: Any) -> None:
                config = alembic_config(url)
                config.attributes["connection"] = connection
                step = command.downgrade if revision == "0026" and seeded else command.upgrade
                step(config, revision)

            try:
                async with engine.begin() as connection:
                    await connection.run_sync(run)
                    done = await connection.execute(text(statement))
                    return done.all() if done.returns_rows else None
            finally:
                await engine.dispose()

        return asyncio.run(go())

    seeded = False
    names = "id, org_id, username, role, auth_provider, created_at"
    move(
        "0026",
        f"INSERT INTO users ({names}) VALUES "  # noqa: S608
        f"('u1', '{DEFAULT_ORG}', 'old', 'admin', 'password', CURRENT_TIMESTAMP)",
    )
    seeded = True
    look = "SELECT username, role, group_role, access_until FROM users"
    assert [tuple(r) for r in move("0028", look)] == [("old", "admin", None, None)]
    assert [tuple(r) for r in move("0026")] == [(1,)]
    assert [tuple(r) for r in move("0028", look)] == [("old", "admin", None, None)]
