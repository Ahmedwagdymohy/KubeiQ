"""The company's OpenID Connect provider in the free core: people are allowed by email (ADR 0039).

These run with and without the commercial package next to the backend. Groups that decide roles
are tested there.
"""

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.api.v1 import oidc as oidc_api
from kubeiq.auth import deps, providers
from kubeiq.auth.oidc import config, protocol
from kubeiq.auth.oidc.config import GroupRule, Oidc, Provider
from kubeiq.auth.oidc.person import Person
from kubeiq.auth.tokens import aware
from kubeiq.core.extensions import Extensions
from kubeiq.db.models import ExternalIdentity, User
from kubeiq.db.session import get_sessionmaker
from kubeiq.main import create_app
from tests.conftest import AUTH
from tests.fake_oidc import CLIENT_ID, CLIENT_SECRET, FakeOidc
from tests.test_auth import _sign_in
from tests.test_google_signin import enable as enable_google

SETTINGS = "/api/v1/settings/oidc"
START = "/api/v1/auth/sso/oidc/start"
CALLBACK = "/api/v1/auth/sso/oidc/callback"
ADDRESS = "http://testserver"


@pytest.fixture(autouse=True)
def _nothing_remembered() -> None:
    for counter in (deps.throttle, oidc_api.stray):
        counter._failures.clear()
    protocol._cache.clear()


@pytest.fixture
def idp() -> Iterator[FakeOidc]:
    fake = FakeOidc()
    fake.without = {"groups"}  # a provider that says nothing about groups
    yield fake
    fake.close()


def db[T](work: Callable[[AsyncSession], Awaitable[T]]) -> T:
    async def run() -> T:
        async with get_sessionmaker()() as session:
            return await work(session)

    return asyncio.run(run())


def values(idp: FakeOidc, **more: Any) -> dict[str, Any]:
    return {
        "enabled": True,
        "address": ADDRESS,
        "issuer": idp.issuer,
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
    } | more


def turn_on(client: TestClient, idp: FakeOidc, **more: Any) -> dict[str, Any]:
    response = client.put(SETTINGS, json=values(idp, **more))
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


def allow(client: TestClient, email: str, role: str = "viewer", **more: Any) -> Any:
    return client.post("/api/v1/users/invite", json={"email": email, "role": role} | more)


def sign_in(client: TestClient, idp: FakeOidc, next: str = "/") -> tuple[TestClient, Any]:
    """A new browser goes to the provider and comes back."""
    browser = TestClient(client.app, follow_redirects=False)
    start = browser.get(START, params={"next": next})
    assert start.status_code == 303, start.text
    back = idp.approve(start.headers["location"])
    return browser, browser.get(CALLBACK, params=back)


def error(response: Any) -> str:
    assert response.status_code == 303, response.text
    return (parse_qs(urlsplit(response.headers["location"]).query).get("error") or [""])[0]


def me(browser: TestClient) -> Any:
    response = browser.get("/api/v1/auth/me")
    return response.json() if response.status_code == 200 else None


def user(client: TestClient, name: str) -> dict[str, Any]:
    users = client.get("/api/v1/users").json()["users"]
    return next(u for u in users if u["username"] == name)


def refusals(client: TestClient) -> list[str]:
    events = client.get("/api/v1/audit", params={"limit": 200}).json()
    return [e["detail"] for e in events if e["action"] == "auth.login" and not e["ok"]]


@pytest.fixture
def on(client: TestClient, idp: FakeOidc) -> TestClient:
    """A project, and OpenID Connect turned on."""
    assert client.post("/api/v1/projects", json={"name": "Shop"}).status_code == 201
    turn_on(client, idp)
    return client


# ---------- Settings ----------


def test_it_is_free_off_by_default_and_the_secret_is_write_only(
    client: TestClient, idp: FakeOidc
) -> None:
    assert client.get("/api/v1/plan").json()["plan"] == "Free"
    start = client.get(SETTINGS).json()
    assert start["by_groups"] is False and start["provider"]["enabled"] is False
    assert start["provider"]["redirect_uri"] == f"{ADDRESS}{CALLBACK}"
    assert client.get("/api/v1/auth/providers").json()["sso"] == []

    missing = client.put(SETTINGS, json={"enabled": True, "address": ADDRESS})
    assert missing.status_code == 422 and missing.json()["detail"] == "Add the issuer to turn it on"
    plain = client.put(SETTINGS, json=values(idp, issuer="http://idp.example"))
    assert plain.status_code == 422 and "https://" in plain.json()["detail"]

    saved = turn_on(client, idp, label="Acme SSO")["provider"]
    assert saved["secret_set"] is True and "client_secret" not in saved
    assert CLIENT_SECRET not in client.get(SETTINGS).text
    assert CLIENT_SECRET not in client.get("/api/v1/audit").text
    assert client.get("/api/v1/auth/providers").json()["sso"] == [
        {"id": "oidc", "label": "Acme SSO", "path": "/auth/sso/oidc/start", "form": False}
    ]
    # Saved again without the secret: it is kept, because it still goes to the same place.
    assert client.put(SETTINGS, json=values(idp, client_secret=None)).status_code == 200
    assert client.get(SETTINGS).json()["provider"]["secret_set"] is True
    moved = client.put(SETTINGS, json=values(idp, client_secret=None, client_id="other"))
    assert moved.status_code == 422 and "client secret" in moved.json()["detail"]

    log = [e for e in client.get("/api/v1/audit").json() if e["action"] == "settings.sso"]
    assert log[-1]["target"] == "OpenID Connect" and log[-1]["detail"].startswith("on, changed")


def test_only_admins_reach_the_settings(client: TestClient, idp: FakeOidc) -> None:
    client.post("/api/v1/users", json={"username": "dev", "password": "dev-password"})
    dev = _sign_in(client, "dev", "dev-password")
    for who, code in ((dev, 403), (TestClient(client.app), 401)):
        assert who.get(SETTINGS).status_code == code
        assert who.put(SETTINGS, json=values(idp)).status_code == code
        assert who.post(f"{SETTINGS}/test", json={"settings": values(idp)}).status_code == code


def test_test_connection_tries_the_form_before_it_is_saved(
    client: TestClient, idp: FakeOidc
) -> None:
    works = client.post(f"{SETTINGS}/test", json={"settings": values(idp)}).json()
    assert works["ok"] is True and "its keys can be read" in works["message"]
    early = client.post(f"{SETTINGS}/test", json={"settings": {"address": ADDRESS}}).json()
    assert early == {"ok": False, "message": "Add the issuer first"}
    idp.discovery = {"issuer": "https://someone-else.example"}
    wrong = client.post(f"{SETTINGS}/test", json={"settings": values(idp)}).json()
    assert wrong["ok"] is False and "another issuer" in wrong["message"]
    assert client.get(SETTINGS).json()["provider"]["enabled"] is False  # nothing was saved


# ---------- By invitation ----------


def test_an_allowed_email_signs_in_and_keeps_the_account(on: TestClient, idp: FakeOidc) -> None:
    assert on.get("/api/v1/users").json()["invite_with"] == ["oidc"]
    allowed = allow(on, "Alice@acme.io").json()
    assert (allowed["auth_provider"], allowed["password"], allowed["status"]) == (
        "oidc",
        None,
        "invited",
    )

    browser, back = sign_in(on, idp, next="/doctor")
    assert back.headers["location"] == "/doctor"
    mine = me(browser)
    assert (mine["username"], mine["auth_provider"]) == ("alice@acme.io", "oidc")
    assert [p["role"] for p in mine["projects"]] == ["viewer"]
    assert user(on, "alice@acme.io")["status"] == "active"
    first = [e for e in on.get("/api/v1/audit").json() if e["action"] == "auth.sso.connect"]
    assert first[0]["detail"] == "OpenID Connect, first sign-in of an invited account"

    # From now on the provider's own id decides: a new address changes nothing.
    idp.claims = {"email": "alice.smith@acme.io"}
    again, _ = sign_in(on, idp)
    assert me(again)["username"] == "alice@acme.io"
    assert len(on.get("/api/v1/users").json()["users"]) == 2


def test_nobody_else_gets_in_and_no_account_is_made(on: TestClient, idp: FakeOidc) -> None:
    browser, back = sign_in(on, idp)  # alice@acme.io, whom nobody allowed
    assert error(back) == "not_invited" and me(browser) is None
    assert refusals(on)[0] == "Not allowed under Users"
    assert len(on.get("/api/v1/users").json()["users"]) == 1

    idp.without |= {"email"}
    assert error(sign_in(on, idp)[1]) == "not_invited"
    assert refusals(on)[0] == "The provider sent no email address for this person"


def test_an_email_never_opens_an_account_that_has_another_way_in(
    on: TestClient, idp: FakeOidc, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = {"username": "alice@acme.io", "password": "alice-password"}
    assert on.post("/api/v1/users", json=body).status_code == 201
    assert error(sign_in(on, idp)[1]) == "not_invited"
    assert me(_sign_in(on, "alice@acme.io", "alice-password")) is not None

    enable_google(on)
    assert on.get("/api/v1/users").json()["invite_with"] == ["google", "oidc"]
    assert allow(on, "bob@acme.io").json()["auth_provider"] == "google"  # the default stays
    idp.claims = {"sub": "bob", "email": "bob@acme.io"}
    assert error(sign_in(on, idp)[1]) == "not_invited"
    assert allow(on, "carol@acme.io", sign_in="oidc").json()["auth_provider"] == "oidc"
    idp.claims = {"sub": "carol", "email": "carol@acme.io"}
    assert me(sign_in(on, idp)[0])["username"] == "carol@acme.io"


def test_an_invitation_is_taken_once(on: TestClient, idp: FakeOidc) -> None:
    allow(on, "alice@acme.io", "admin")
    assert me(sign_in(on, idp)[0])["role"] == "admin"
    idp.claims = {"sub": "someone-else"}  # who was given the same address at the provider
    browser, back = sign_in(on, idp)
    assert error(back) == "not_invited" and me(browser) is None


def test_an_address_the_provider_does_not_vouch_for_is_not_used(
    on: TestClient, idp: FakeOidc
) -> None:
    allow(on, "alice@acme.io")
    for unverified in (False, "false"):  # some providers send text
        idp.claims = {"email_verified": unverified}
        assert error(sign_in(on, idp)[1]) == "not_invited"
    # Entra ID says nothing about the address; its sign-in name is one.
    idp.without |= {"email", "email_verified"}
    idp.claims = {"preferred_username": "Alice@Acme.io"}
    assert me(sign_in(on, idp)[0])["username"] == "alice@acme.io"


def test_the_providers_answer_counts_for_a_while(client: TestClient, idp: FakeOidc) -> None:
    client.post("/api/v1/projects", json={"name": "Shop"})
    turn_on(client, idp, recheck_hours=2)
    allow(client, "alice@acme.io")
    browser, _ = sign_in(client, idp)

    async def until(session: AsyncSession) -> datetime | None:
        row = await session.scalar(select(User).where(User.username == "alice@acme.io"))
        assert row is not None
        return row.access_until

    left = aware(db(until) or datetime.now(UTC)) - datetime.now(UTC)
    assert timedelta(hours=1, minutes=59) < left <= timedelta(hours=2)

    async def end(session: AsyncSession) -> None:
        row = await session.scalar(select(User).where(User.username == "alice@acme.io"))
        assert row is not None
        row.access_until = datetime.now(UTC) - timedelta(seconds=1)
        await session.commit()

    db(end)
    assert me(browser) is None  # until the next sign-in
    assert me(sign_in(client, idp)[0]) is not None


def test_answers_that_do_not_belong_are_refused(on: TestClient, idp: FakeOidc) -> None:
    allow(on, "alice@acme.io")

    def begin() -> tuple[TestClient, dict[str, str]]:
        browser = TestClient(on.app, follow_redirects=False)
        return browser, idp.approve(browser.get(START).headers["location"])

    browser, back = begin()
    assert error(browser.get(CALLBACK, params=back | {"state": "another"})) == "expired"
    assert error(browser.get(CALLBACK, params=back)) == "expired"  # that sign-in is over
    _, back = begin()
    other = TestClient(on.app, follow_redirects=False)  # a browser that did not start it
    assert error(other.get(CALLBACK, params=back)) == "expired"
    browser, back = begin()
    assert error(browser.get(CALLBACK, params={"state": back["state"]})) == "cancelled"
    browser, back = begin()
    wrong = back | {"iss": "https://someone-else.example"}
    assert error(browser.get(CALLBACK, params=wrong)) == "failed"

    browser, back = begin()
    assert on.put(SETTINGS, json=values(idp, enabled=False)).status_code == 200
    assert error(browser.get(CALLBACK, params=back)) == "sso_off"
    assert error(browser.get(START)) == "sso_off"
    assert me(browser) is None


# ---------- Changing how someone signs in ----------


def test_an_admin_moves_an_account_to_the_company_sign_in(on: TestClient, idp: FakeOidc) -> None:
    body = {"username": "alice@acme.io", "password": "alice-password"}
    alice = on.post("/api/v1/users", json=body).json()
    project = on.get("/api/v1/projects").json()[0]
    members = {"name": "Shop", "members": [{"user_id": alice["id"], "role": "editor"}]}
    assert on.put(f"/api/v1/projects/{project['id']}", json=members).status_code == 200
    old = _sign_in(on, "alice@acme.io", "alice-password")

    moved = on.patch(f"/api/v1/users/{alice['id']}", json={"company_sign_in": True})
    assert moved.status_code == 200 and moved.json()["auth_provider"] == "oidc"
    assert me(old) is None  # the sessions opened with the password ended
    login = {"username": "alice@acme.io", "password": "alice-password"}
    assert TestClient(on.app).post("/api/v1/auth/login", json=login).status_code == 401
    mine = me(sign_in(on, idp)[0])
    assert [p["role"] for p in mine["projects"]] == ["editor"]  # what they had
    again = on.patch(f"/api/v1/users/{alice['id']}", json={"company_sign_in": True})
    assert again.status_code == 409

    dev = on.post("/api/v1/users", json={"username": "dev", "password": "dev-password"}).json()
    no_email = on.patch(f"/api/v1/users/{dev['id']}", json={"company_sign_in": True})
    assert no_email.status_code == 409 and "is not one" in no_email.json()["detail"]
    on.put(SETTINGS, json=values(idp, enabled=False))
    off = on.patch(f"/api/v1/users/{dev['id']}", json={"company_sign_in": True})
    assert off.status_code == 409 and "Turn on OpenID Connect" in off.json()["detail"]


def test_give_a_password_is_the_way_back(on: TestClient, idp: FakeOidc) -> None:
    alice = allow(on, "alice@acme.io").json()
    assert me(sign_in(on, idp)[0]) is not None
    given = on.patch(f"/api/v1/users/{alice['id']}", json={"reset_password": True}).json()
    assert given["auth_provider"] == "password"
    assert me(_sign_in(on, "alice@acme.io", given["password"])) is not None
    assert error(sign_in(on, idp)[1]) == "not_invited"  # the provider opens it no more

    async def identities(session: AsyncSession) -> int:
        return len((await session.scalars(select(ExternalIdentity))).all())

    assert db(identities) == 0


# ---------- Groups belong to an extension ----------


def test_groups_are_kept_but_not_set_here(on: TestClient, idp: FakeOidc) -> None:
    async def add_rule(session: AsyncSession) -> None:
        saved = await config.load(session, Oidc)
        rule = GroupRule(group="kubeiq-admins", role="admin")
        await config.save(session, saved.model_copy(update={"rules": [rule]}))

    db(add_rule)
    assert on.get(SETTINGS).json()["by_groups"] is True
    assert on.get("/api/v1/users").json()["invite_with"] == []  # groups decide, not invitations
    typed = [{"group": "everyone", "role": "admin", "project_id": None}]
    assert on.put(SETTINGS, json=values(idp, rules=typed)).status_code == 200
    kept = on.get(SETTINGS).json()["provider"]["rules"]
    assert [r["group"] for r in kept] == ["kubeiq-admins"]

    assert on.put(SETTINGS, json=values(idp, rules=[])).status_code == 200
    assert on.get(SETTINGS).json()["by_groups"] is False
    log = [e for e in on.get("/api/v1/audit").json() if e["action"] == "settings.sso"]
    assert "groups removed" in log[0]["detail"]


class Groups:
    """An extension that decides who a person is."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str | None]] = []

    async def options(self, session: AsyncSession) -> list[providers.SignInOption]:
        return []

    async def check_password(self, session: AsyncSession, user: User, password: str) -> bool:
        return False

    async def company_user(
        self, session: AsyncSession, provider: Provider, person: Person, link_to: str | None
    ) -> User | None:
        self.asked.append((person.subject, link_to))
        if person.subject != "known-to-the-extension":
            return None
        return await session.scalar(select(User).where(User.username == "dev"))


def test_an_extension_is_asked_first(client: TestClient, idp: FakeOidc) -> None:
    source = Groups()
    app = create_app(extensions=Extensions(sign_in=source))
    try:
        with TestClient(app, headers=AUTH) as admin:
            admin.post("/api/v1/projects", json={"name": "Shop"})
            turn_on(admin, idp)
            admin.post("/api/v1/users", json={"username": "dev", "password": "dev-password"})
            idp.claims = {"sub": "known-to-the-extension"}
            assert me(sign_in(admin, idp)[0])["username"] == "dev"
            idp.claims = {"sub": "someone"}  # not the extension's: core's rule, by invitation
            assert error(sign_in(admin, idp)[1]) == "not_invited"
            assert source.asked == [("known-to-the-extension", None), ("someone", None)]
    finally:
        providers.use(None)
