"""The company's OpenID Connect provider in the free core: people are allowed by email (ADR 0039).

These run with and without the commercial package next to the backend. Groups that decide roles
are tested there.
"""

import asyncio
import time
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
from kubeiq.auth.oidc.person import Person, address
from kubeiq.auth.tokens import aware
from kubeiq.core.config import get_settings
from kubeiq.core.extensions import Extensions
from kubeiq.db.models import ExternalIdentity, GroupMembership, RefusedIdentity, User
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
    for counter in (deps.throttle, oidc_api.stray, oidc_api.callers):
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


async def identities(session: AsyncSession) -> int:
    return len((await session.scalars(select(ExternalIdentity))).all())


async def refused(session: AsyncSession) -> int:
    return len((await session.scalars(select(RefusedIdentity))).all())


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
    assert refusals(on)[0] == "The provider vouched for no email address of this person"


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
    allow(on, "alice@acme.io", "editor")
    assert me(sign_in(on, idp)[0])["role"] == "user"
    idp.claims = {"sub": "someone-else"}  # who was given the same address at the provider
    browser, back = sign_in(on, idp)
    assert error(back) == "not_invited" and me(browser) is None


def test_an_address_the_provider_does_not_vouch_for_is_not_used(
    on: TestClient, idp: FakeOidc
) -> None:
    """Only an address the provider says it verified opens an invitation. Anything else, people
    may be able to set for themselves."""
    allow(on, "alice@acme.io")
    for unverified in (False, "false", "FALSE", 0, "no", "", None, "yes", 1):
        idp.claims = {"email_verified": unverified, "preferred_username": "alice@acme.io"}
        assert error(sign_in(on, idp)[1]) == "not_invited", unverified
    idp.without |= {"email_verified"}  # says nothing either way
    idp.claims = {"preferred_username": "alice@acme.io"}
    assert error(sign_in(on, idp)[1]) == "not_invited"
    idp.without |= {"email"}  # only a sign-in name, which is the address (Entra ID)
    assert error(sign_in(on, idp)[1]) == "not_invited"
    assert "vouched for no email" in refusals(on)[0]
    assert user(on, "alice@acme.io")["status"] == "invited"  # still theirs to take

    idp.without = {"groups"}
    idp.claims = {"email_verified": "true"}  # some providers send text (Amazon Cognito)
    assert me(sign_in(on, idp)[0])["username"] == "alice@acme.io"


def test_an_admin_can_trust_an_address_the_provider_does_not_call_verified(
    on: TestClient, idp: FakeOidc
) -> None:
    allow(on, "alice@acme.io")
    saved = turn_on(on, idp, email_unstated=True)["provider"]
    assert (saved["email_unstated"], saved["email_from_username"]) == (True, False)
    log = [e for e in on.get("/api/v1/audit").json() if e["action"] == "settings.sso"]
    assert "does not call verified opens an invitation: on" in log[0]["detail"]

    idp.claims = {"email_verified": False}  # disowned is still disowned
    assert error(sign_in(on, idp)[1]) == "not_invited"
    idp.without |= {"email_verified"}
    idp.claims = {"email": "mallory@acme.io", "preferred_username": "alice@acme.io"}
    assert error(sign_in(on, idp)[1]) == "not_invited"  # the sign-in name is another switch
    idp.claims = {}
    assert me(sign_in(on, idp)[0])["username"] == "alice@acme.io"


def test_an_admin_can_trust_the_sign_in_name(on: TestClient, idp: FakeOidc) -> None:
    """Entra ID: no ``email_verified``, and the sign-in name is an address its admins manage."""
    allow(on, "alice@acme.io")
    turn_on(on, idp, email_from_username=True)
    idp.without |= {"email", "email_verified"}
    idp.claims = {"preferred_username": "bob@acme.io"}
    assert error(sign_in(on, idp)[1]) == "not_invited"
    idp.claims = {"preferred_username": "alice"}  # not an address
    assert error(sign_in(on, idp)[1]) == "not_invited"
    idp.claims = {"preferred_username": "Alice@Acme.io"}
    assert me(sign_in(on, idp)[0])["username"] == "alice@acme.io"


def test_an_address_in_another_alphabet_is_nobodys(on: TestClient, idp: FakeOidc) -> None:
    """The Kelvin sign turns into "k" in lower case. It must not pass for one."""
    assert address("Bok@Acme.io") == "bok@acme.io"
    for odd in ("bo\u212a@acme.io", "bok@acme.\u0131o", "bök@acme.io", "bok@acme", "a b@acme.io"):
        assert address(odd) is None, odd
    assert address("x" * 250 + "@acme.io") is None and address(None) is None

    allow(on, "bok@acme.io")
    idp.claims = {"email": "bo\u212a@acme.io"}
    assert error(sign_in(on, idp)[1]) == "not_invited"
    turn_on(on, idp, email_from_username=True)
    idp.claims = {"email": "x@acme.io", "preferred_username": "BO\u212a@acme.io"}
    assert error(sign_in(on, idp)[1]) == "not_invited"
    assert user(on, "bok@acme.io")["status"] == "invited"

    refused = allow(on, "bo\u212a@acme.io")  # and no invitation is saved in such a form
    assert refused.status_code == 422 and "plain letters" in refused.json()["detail"]


def test_what_the_provider_says_about_an_address() -> None:
    def emails(claims: dict[str, Any], **switches: bool) -> tuple[str, ...]:
        settings = Oidc(issuer="https://login.example.com", **switches)
        return protocol._person(settings, {"sub": "1"} | claims).emails

    mail = {"email": "A@acme.io", "preferred_username": "u@acme.io"}
    assert emails(mail | {"email_verified": True}) == ("a@acme.io",)
    assert emails(mail | {"email_verified": "True"}) == ("a@acme.io",)
    for value in (False, "false", 0, 1, "yes", "no", [], {}):
        assert emails(mail | {"email_verified": value}) == (), value
        assert emails(mail | {"email_verified": value}, email_unstated=True) == (), value
    assert emails(mail) == ()
    assert emails(mail, email_unstated=True) == ("a@acme.io",)
    assert emails(mail, email_from_username=True) == ("u@acme.io",)
    both = emails(mail | {"email_verified": True}, email_from_username=True)
    assert both == ("a@acme.io", "u@acme.io")
    assert emails({"email": ["a@acme.io"], "email_verified": True}) == ()


# ---------- An invitation to be an admin ----------


def test_an_admin_invitation_waits_until_an_admin_confirms_who_took_it(
    on: TestClient, idp: FakeOidc
) -> None:
    alice = allow(on, "alice@acme.io", "admin").json()
    first = f"/api/v1/users/{alice['id']}/first-sign-in"
    assert on.post(first).status_code == 409  # nobody took it yet

    idp.claims = {"sub": "mallory", "name": "Alice A."}
    browser, back = sign_in(on, idp)
    assert error(back) == "pending" and me(browser) is None
    assert error(sign_in(on, idp)[1]) == "pending"  # and not at a second try
    seen = user(on, "alice@acme.io")
    assert (seen["status"], seen["waiting_as"]) == ("waiting", "alice@acme.io, Alice A.")
    # What the admin is shown: the id the provider gives them, which they cannot choose, and
    # how the address came to count.
    assert (seen["identity"]["subject"], seen["identity"]["matched_by"]) == ("mallory", "verified")
    assert seen["identity"]["since"]
    actions = [e["action"] for e in on.get("/api/v1/audit").json()]
    assert "auth.sso.pending" in actions and "auth.sso.connect" not in actions

    # It was not Alice. The invitation is open again, for the person it was meant for.
    assert on.delete(first).status_code == 204
    assert user(on, "alice@acme.io")["status"] == "invited" and db(identities) == 0
    # Whoever was refused does not get it again, so they cannot keep it from Alice.
    assert error(sign_in(on, idp)[1]) == "not_invited"
    assert refusals(on)[0] == "An admin said this is not the person invited"
    assert user(on, "alice@acme.io")["status"] == "invited"
    idp.claims = {"sub": "alice"}
    assert error(sign_in(on, idp)[1]) == "pending"
    idp.claims = {"sub": "mallory"}
    assert error(sign_in(on, idp)[1]) == "not_invited"  # taken, by Alice

    assert on.post(first).status_code == 204
    assert on.post(first).status_code == 409
    idp.claims = {"sub": "alice"}
    mine = me(sign_in(on, idp)[0])
    assert (mine["username"], mine["role"]) == ("alice@acme.io", "admin")
    assert user(on, "alice@acme.io")["waiting_as"] is None
    log = {e["action"]: e["detail"] for e in on.get("/api/v1/audit").json()}
    assert "provider id mallory" in log["user.first_sign_in.refuse"]
    assert "provider id alice" in log["user.first_sign_in.confirm"]
    assert "address verified by the provider" in log["user.first_sign_in.confirm"]
    assert db(refused) == 0  # taken for good: nothing to remember


def test_a_refusal_lasts_as_long_as_the_invitation(on: TestClient, idp: FakeOidc) -> None:
    alice = allow(on, "alice@acme.io", "admin").json()
    idp.claims = {"sub": "mallory"}
    assert error(sign_in(on, idp)[1]) == "pending"
    assert on.delete(f"/api/v1/users/{alice['id']}/first-sign-in").status_code == 204
    assert db(refused) == 1 and error(sign_in(on, idp)[1]) == "not_invited"

    # The invitation is removed and made again: a new one, for whoever the address belongs to.
    assert on.delete(f"/api/v1/users/{alice['id']}").status_code == 204
    assert db(refused) == 0
    again = allow(on, "alice@acme.io", "admin").json()
    assert error(sign_in(on, idp)[1]) == "pending"
    assert on.delete(f"/api/v1/users/{again['id']}/first-sign-in").status_code == 204
    assert db(refused) == 1
    # A password instead ends the invitation too.
    assert (
        on.patch(f"/api/v1/users/{again['id']}", json={"reset_password": True}).status_code == 200
    )
    assert db(refused) == 0


def test_the_admin_sees_how_the_address_came_to_count(on: TestClient, idp: FakeOidc) -> None:
    turn_on(on, idp, email_from_username=True, email_unstated=True)
    for name, role in (("a@acme.io", "admin"), ("b@acme.io", "admin"), ("c@acme.io", "viewer")):
        allow(on, name, role)
    idp.without |= {"email_verified"}
    idp.claims = {"sub": "id-a", "email": "a@acme.io"}
    assert error(sign_in(on, idp)[1]) == "pending"
    idp.claims = {"sub": "id-b", "email": "x@acme.io", "preferred_username": "b@acme.io"}
    assert error(sign_in(on, idp)[1]) == "pending"
    idp.without = {"groups"}
    idp.claims = {"sub": "id-c", "email": "c@acme.io"}
    assert me(sign_in(on, idp)[0])["username"] == "c@acme.io"
    shown = {n: user(on, n)["identity"] for n in ("a@acme.io", "b@acme.io", "c@acme.io")}
    assert {n: (i["subject"], i["matched_by"]) for n, i in shown.items()} == {
        "a@acme.io": ("id-a", "unstated"),
        "b@acme.io": ("id-b", "username"),
        "c@acme.io": ("id-c", "verified"),
    }
    assert user(on, "admin")["identity"] is None


def test_making_a_signed_in_account_an_admin_says_whose_it_is(
    on: TestClient, idp: FakeOidc
) -> None:
    """A viewer's invitation is taken without anyone confirming it. Whoever took it becomes the
    admin, so the admin who promotes them is shown who that is, and the log keeps it."""
    turn_on(on, idp, email_from_username=True)
    alice = allow(on, "alice@acme.io").json()
    idp.without |= {"email", "email_verified"}
    idp.claims = {"sub": "id-7", "preferred_username": "alice@acme.io"}
    assert me(sign_in(on, idp)[0])["role"] == "user"
    seen = user(on, "alice@acme.io")["identity"]
    assert (seen["subject"], seen["matched_by"]) == ("id-7", "username")

    assert on.patch(f"/api/v1/users/{alice['id']}", json={"role": "admin"}).status_code == 200
    assert me(sign_in(on, idp)[0])["role"] == "admin"  # no new waiting
    detail = next(e for e in on.get("/api/v1/audit").json() if e["action"] == "user.update")[
        "detail"
    ]
    assert detail.startswith("role admin; provider id id-7, first sign-in ")
    assert "taken from the sign-in name" in detail
    on.patch(f"/api/v1/users/{alice['id']}", json={"role": "user"})
    detail = next(e for e in on.get("/api/v1/audit").json() if e["action"] == "user.update")[
        "detail"
    ]
    assert detail == "role user"


def test_only_admins_confirm_and_a_viewer_needs_nobody(on: TestClient, idp: FakeOidc) -> None:
    allow(on, "alice@acme.io")
    viewer, _ = sign_in(on, idp)
    assert me(viewer)["role"] == "user"  # no waiting for an invitation that is not an admin's
    bob = allow(on, "bob@acme.io", "admin").json()
    idp.claims = {"sub": "bob", "email": "bob@acme.io"}
    assert error(sign_in(on, idp)[1]) == "pending"
    for call in (viewer.post, viewer.delete, TestClient(on.app).post):
        assert call(f"/api/v1/users/{bob['id']}/first-sign-in").status_code in (401, 403)
    assert user(on, "bob@acme.io")["status"] == "waiting"


def test_a_viewer_who_is_made_admin_before_signing_in_waits_too(
    on: TestClient, idp: FakeOidc
) -> None:
    alice = allow(on, "alice@acme.io").json()
    assert on.patch(f"/api/v1/users/{alice['id']}", json={"role": "admin"}).status_code == 200
    assert error(sign_in(on, idp)[1]) == "pending"
    # Giving them a password instead ends the wait, like any other way out of the provider.
    assert on.patch(f"/api/v1/users/{alice['id']}", json={"reset_password": True}).json()[
        "password"
    ]
    assert user(on, "alice@acme.io")["status"] != "waiting" and db(identities) == 0


def test_an_admin_moved_to_the_company_sign_in_waits_too(on: TestClient, idp: FakeOidc) -> None:
    body = {"username": "alice@acme.io", "password": "alice-password", "role": "admin"}
    alice = on.post("/api/v1/users", json=body).json()
    moved = on.patch(f"/api/v1/users/{alice['id']}", json={"company_sign_in": True})
    assert moved.status_code == 200
    assert error(sign_in(on, idp)[1]) == "pending"
    assert on.post(f"/api/v1/users/{alice['id']}/first-sign-in").status_code == 204
    assert me(sign_in(on, idp)[0])["role"] == "admin"

    odd = {"username": "bob@acme..io", "password": "bob-password"}
    bob = on.post("/api/v1/users", json=odd).json()  # not in the form invitations are matched in
    refused = on.patch(f"/api/v1/users/{bob['id']}", json={"company_sign_in": True})
    assert refused.status_code == 409 and "plain letters" in refused.json()["detail"]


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


def by_groups(name: str, project: str) -> Callable[[AsyncSession], Awaitable[None]]:
    """As an extension leaves it: groups are saved, and gave this user admin and an editor's
    place in the project."""

    async def work(session: AsyncSession) -> None:
        saved = await config.load(session, Oidc)
        rule = GroupRule(group="kubeiq-admins", role="admin")
        await config.save(session, saved.model_copy(update={"rules": [rule]}))
        found = await session.scalar(select(User).where(User.username == name))
        assert found is not None
        found.group_role = "admin"
        await session.merge(GroupMembership(project_id=project, user_id=found.id, role="editor"))
        await session.commit()

    return work


def access(client: TestClient, name: str) -> tuple[str, bool, list[str]]:
    seen = user(client, name)
    return seen["role"], seen["group_admin"], sorted(p["role"] for p in seen["projects"])


def test_groups_that_nothing_reads_give_nothing(client: TestClient, idp: FakeOidc) -> None:
    """The commercial package is gone and its groups are still saved: what they gave people
    cannot be kept up to date, so it ends, and an admin is not stuck with it."""
    with TestClient(create_app(extensions=Extensions()), headers=AUTH) as on:
        project = on.post("/api/v1/projects", json={"name": "Shop"}).json()["id"]
        turn_on(on, idp)
        alice = allow(on, "alice@acme.io").json()
        sign_in(on, idp)
        db(by_groups("alice@acme.io", project))
        assert access(on, "alice@acme.io") == ("admin", True, ["editor"])

        # An admin can take it away, where before the answer was "take them out of the group".
        assert on.patch(f"/api/v1/users/{alice['id']}", json={"role": "user"}).status_code == 200
        assert access(on, "alice@acme.io")[:2] == ("user", False)

        db(by_groups("alice@acme.io", project))
        mine = me(sign_in(on, idp)[0])  # the next sign-in ends it by itself
        assert (mine["role"], [p["role"] for p in mine["projects"]]) == ("user", ["viewer"])
        assert access(on, "alice@acme.io") == ("user", False, ["viewer"])

        db(by_groups("alice@acme.io", project))
        assert on.put(SETTINGS, json=values(idp, rules=[])).status_code == 200  # and so does this
        assert access(on, "alice@acme.io") == ("user", False, ["viewer"])


def test_removing_the_groups_makes_their_access_hand_set(client: TestClient, idp: FakeOidc) -> None:
    """Where groups are read, removing them keeps what people have, as if an admin had set it,
    so that an admin can change it. Nobody stays an admin that nobody can demote."""
    app = create_app(extensions=Extensions(sign_in=Groups()))
    try:
        with TestClient(app, headers=AUTH) as admin:
            project = admin.post("/api/v1/projects", json={"name": "Shop"}).json()["id"]
            turn_on(admin, idp)
            alice = allow(admin, "alice@acme.io").json()
            sign_in(admin, idp)
            bob = admin.post("/api/v1/users", json={"username": "bob", "password": "bob-password"})
            db(by_groups("alice@acme.io", project))
            db(by_groups("bob", project))  # not this provider's account: left alone
            stuck = admin.patch(f"/api/v1/users/{alice['id']}", json={"role": "user"})
            assert stuck.status_code == 409 and "group" in stuck.json()["detail"]

            assert admin.put(SETTINGS, json=values(idp, rules=[])).status_code == 200
            assert access(admin, "alice@acme.io") == ("admin", False, ["editor"])
            assert access(admin, "bob")[1] is True
            mine = me(sign_in(admin, idp)[0])  # and signing in does not take it away
            assert (mine["role"], [p["role"] for p in mine["projects"]]) == ("admin", ["editor"])
            freed = admin.patch(f"/api/v1/users/{alice['id']}", json={"role": "user"})
            assert freed.status_code == 200 and freed.json()["role"] == "user"
            assert bob.status_code == 201
    finally:
        providers.use(None)


# ---------- Anyone can open these routes ----------


def test_one_address_cannot_keep_the_provider_busy(
    on: TestClient, idp: FakeOidc, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "sso_answers_per_minute", 3)
    browser = TestClient(on.app, follow_redirects=False)

    def answer(code: str = "x") -> str:
        start = browser.get(START)
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        return error(browser.get(CALLBACK, params={"state": state, "code": code}))

    # Opening the sign-in costs nothing and is never counted: behind a proxy that hides
    # addresses, one visitor must not close the door for everyone.
    for _ in range(20):
        assert browser.get(START).headers["location"].startswith(idp.issuer)
    assert not oidc_api.callers._failures and refusals(on) == []

    assert answer() == "failed"  # reached the provider
    assert error(browser.get(CALLBACK, params={"state": "none", "code": "x"})) == "expired"
    assert answer("") == "cancelled"  # failed before the provider
    asked, recorded = len(idp.requests), len(refusals(on))

    assert answer() == "slow_down"
    assert (len(idp.requests), len(refusals(on))) == (asked, recorded)  # nothing asked or written
    assert browser.get(START).headers["location"].startswith(idp.issuer)  # still opens

    oidc_api.callers._failures.clear()  # a minute later
    allow(on, "alice@acme.io")
    assert me(sign_in(on, idp)[0])["username"] == "alice@acme.io"
    monkeypatch.setattr(get_settings(), "sso_answers_per_minute", 0)  # no limit
    for _ in range(5):
        assert answer() == "failed"


def test_a_counter_keeps_nothing_about_who_went_quiet() -> None:
    counter = deps.LoginThrottle(limit=2, window=0.01)
    for key in ("a", "b", "c"):
        assert counter.blocked(key) is False  # asking leaves no trace
    assert not counter._failures
    assert counter.allow("a") and counter.allow("a") and not counter.allow("a")
    time.sleep(0.02)
    assert counter.blocked("a") is False and not counter._failures


def test_a_provider_that_fails_is_not_asked_again_at_once(
    on: TestClient, idp: FakeOidc, monkeypatch: pytest.MonkeyPatch
) -> None:
    def asked() -> int:
        return sum(path.endswith("openid-configuration") for path in idp.requests)

    idp.discovery = {"issuer": "https://another.example.com"}
    browser = TestClient(on.app, follow_redirects=False)
    for _ in range(5):
        assert error(browser.get(START)) == "failed"
    assert asked() == 1

    test = on.post(f"{SETTINGS}/test", json={"settings": values(idp)}).json()
    assert test["ok"] is False and asked() == 2  # an admin who tests gets a fresh answer
    idp.discovery = {}
    assert error(browser.get(START)) == "failed" and asked() == 2  # still remembered
    monkeypatch.setattr(protocol, "FAILED_SECONDS", 0)  # half a minute later
    assert browser.get(START).headers["location"].startswith(idp.issuer) and asked() == 3
    assert browser.get(START).status_code == 303 and asked() == 3  # and a good answer is kept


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
