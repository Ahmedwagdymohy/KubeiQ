"""Which account a person gets, what they may do, and what ends it (ADR 0031)."""

import asyncio
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from tests.conftest import MASTER_KEY
from tests.fake_oidc import FakeOidc
from tests.test_google_signin import enable as enable_google
from tests.test_google_signin import sign_in as google_sign_in

from conftest import Clock, Start, Vendor
from kubeiq.auth import plan, two_factor
from kubeiq.auth.oidc import protocol as oidc
from kubeiq.db.models import AuthSession, ExternalIdentity, GroupMembership, User
from office import (
    CALLBACK,
    LOGIN,
    START,
    Office,
    access,
    db,
    error,
    me,
    oidc_settings,
    reason,
    sign_in,
)

CONNECT = "/api/v1/me/sso/oidc/connect"


def connect(browser: TestClient, idp: FakeOidc, **proof: str) -> Any:
    answer = browser.post(CONNECT, json=proof)
    if answer.status_code != 200:
        return answer
    return browser.get(CALLBACK, params=idp.approve(answer.json()["url"]))


def token_of(browser: TestClient) -> TestClient:
    """A client that calls with the user's personal API token."""
    made = browser.post("/api/v1/tokens", json={"name": "script"})
    if made.status_code == 404:
        made = browser.post("/api/v1/me/tokens", json={"name": "script"})
    assert made.status_code in (200, 201), made.text
    return TestClient(browser.app, headers={"Authorization": f"Bearer {made.json()['token']}"})


# ---------- Whose account ----------


@pytest.mark.parametrize("role", ["user", "admin"])
def test_an_email_never_opens_an_account_that_exists(on: Office, idp: FakeOidc, role: str) -> None:
    """The takeover: the provider lets people choose their email, or it was someone else's."""
    _, owner = on.local_user("alice@acme.io", role)
    idp.claims["groups"] = ["kubeiq-admins"]
    browser, done = sign_in(on, idp)
    assert error(done) == "name_taken"
    assert me(browser) is None and me(owner)["username"] == "alice@acme.io"
    assert on.user("alice@acme.io")["auth_provider"] == "password"


def test_an_email_that_passed_to_someone_else(on: Office, idp: FakeOidc) -> None:
    first, _ = sign_in(on, idp)
    idp.claims["sub"] = "person-2"
    browser, done = sign_in(on, idp)
    assert error(done) == "name_taken"
    assert me(browser) is None and me(first) is not None


def test_a_new_email_is_still_the_same_person(on: Office, idp: FakeOidc) -> None:
    sign_in(on, idp)
    idp.claims["email"] = "alice.married@acme.io"
    browser, _ = sign_in(on, idp)
    assert me(browser)["username"] == "alice@acme.io"
    assert len(on.names()) == 2


def test_the_same_id_at_another_provider_is_another_person(on: Office, idp: FakeOidc) -> None:
    """An admin moves to another provider, whose person-1 is not the old one."""
    sign_in(on, idp)
    other = FakeOidc()
    try:
        on.turn_on("oidc", **oidc_settings(other))
        assert error(sign_in(on, other)[1]) == "name_taken"
        other.claims["email"] = "bob@acme.io"
        assert me(sign_in(on, other)[0])["username"] == "bob@acme.io"
    finally:
        other.close()


def test_nobody_becomes_the_master_key_admin(on: Office, idp: FakeOidc) -> None:
    for name in ("admin", " Admin ", "admin."):
        idp.claims = {"email": name, "groups": ["kubeiq-viewers"]}
        assert error(sign_in(on, idp)[1]) == "name_taken"
    body = {"username": "admin", "password": MASTER_KEY}
    browser = on.browser()
    assert browser.post(LOGIN, json=body).json()["builtin"] is True
    assert browser.post(CONNECT, json={}).status_code == 400  # and the admin stays the way in
    assert on.admin.post(CONNECT, json={}).status_code == 400


def test_an_unverified_email_is_not_even_a_label(on: Office, idp: FakeOidc) -> None:
    idp.claims = {"email": "ceo@acme.io", "email_verified": False, "preferred_username": "Mallory"}
    assert me(sign_in(on, idp)[0])["username"] == "mallory"


def test_google_does_not_open_a_company_account(
    on: Office, idp: FakeOidc, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Google sign-in goes by email. A leaver, or whoever has that address there, stays out."""
    enable_google(on.admin)
    sign_in(on, idp)
    _, done = google_sign_in(on.admin, monkeypatch, "alice@acme.io")
    assert error(done) == "not_invited"


# ---------- Connecting an account someone already has ----------


def test_connecting_needs_the_accounts_own_password(on: Office, idp: FakeOidc) -> None:
    user_id, browser = on.local_user("dev")
    shop = {"name": "Shop", "scopes": [], "members": [{"user_id": user_id, "role": "editor"}]}
    on.admin.put(f"/api/v1/projects/{on.projects['Shop']}", json=shop)
    elsewhere = on.browser()
    elsewhere.post(LOGIN, json={"username": "dev", "password": "dev-password"})

    assert connect(browser, idp).status_code == 400
    assert connect(browser, idp, password="wrong").status_code == 400  # noqa: S106
    done = connect(browser, idp, password="dev-password")  # noqa: S106
    assert done.headers["location"] == "/settings?sso=connected#account"
    assert me(browser)["auth_provider"] == "oidc" and me(browser)["username"] == "dev"
    assert access(browser) == ("user", {"Shop": "editor"})  # by hand, above the group's viewer
    # The old way in is closed, and so is every session it opened.
    assert me(elsewhere) is None
    assert (
        on.browser().post(LOGIN, json={"username": "dev", "password": "dev-password"}).status_code
        == 401
    )
    assert me(sign_in(on, idp)[0])["username"] == "dev"


def test_connecting_without_a_password_needs_a_sign_in_just_now(
    on: Office, idp: FakeOidc, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Google user has no password to ask for, and a browser left open must not be enough."""
    enable_google(on.admin)
    body = {"email": "gina@acme.io", "role": "admin"}
    assert on.admin.post("/api/v1/users/invite", json=body).json()["password"] is None
    gina, _ = google_sign_in(on.admin, monkeypatch, "gina@acme.io")
    assert me(gina)["username"] == "gina@acme.io"

    async def older(session: AsyncSession) -> None:
        then = datetime.now(UTC) - timedelta(minutes=11)
        await session.execute(update(AuthSession).values(created_at=then))
        await session.commit()

    db(older)
    gina.follow_redirects = False
    assert connect(gina, idp).status_code == 403
    again, _ = google_sign_in(on.admin, monkeypatch, "gina@acme.io")
    again.follow_redirects = False
    assert connect(again, idp).headers["location"] == "/settings?sso=connected#account"


def test_waiting_for_a_provider_does_not_use_the_clusters_threads(
    on: Office, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    def start(*_: Any) -> str:
        seen.append(threading.current_thread().name)
        return "https://login.example.com"

    monkeypatch.setattr(oidc, "start", start)
    assert on.browser().get(START).status_code == 303
    assert seen[0].startswith("sso")


def test_connecting_asks_for_the_code_and_then_leaves_it_to_the_provider(
    on: Office, idp: FakeOidc, monkeypatch: pytest.MonkeyPatch
) -> None:
    step = 60_000_000
    monkeypatch.setattr(two_factor, "current_step", lambda: step)
    _, browser = on.local_user("dev")
    mine = "/api/v1/me/two-factor"
    secret = browser.post(f"{mine}/setup", json={"password": "dev-password"}).json()["secret"]
    browser.post(f"{mine}/confirm", json={"code": two_factor.code_at(secret, step)})
    step += 1
    assert connect(browser, idp, password="dev-password").status_code in (400, 422)  # noqa: S106
    code = two_factor.code_at(secret, step)
    done = connect(browser, idp, password="dev-password", code=code)  # noqa: S106
    assert done.headers["location"] == "/settings?sso=connected#account"
    assert browser.get(mine).json()["available"] is False
    assert me(sign_in(on, idp)[0]) is not None  # and no code that could no longer be managed


def test_someone_elses_browser_cannot_finish_a_connection(on: Office, idp: FakeOidc) -> None:
    _, dev = on.local_user("dev")
    url = dev.post(CONNECT, json={"password": "dev-password"}).json()["url"]
    back = idp.approve(url)
    dev.post("/api/v1/auth/logout")
    dev.post(LOGIN, json={"username": "admin", "password": MASTER_KEY})
    assert error(dev.get(CALLBACK, params=back)) == "expired"
    assert on.user("dev")["auth_provider"] == "password"


def test_a_company_account_connects_to_one_user(on: Office, idp: FakeOidc) -> None:
    sign_in(on, idp)
    _, dev = on.local_user("dev")
    done = connect(dev, idp, password="dev-password")  # noqa: S106
    assert error(done) == "already_connected"
    assert on.user("dev")["auth_provider"] == "password" and me(dev) is not None


def test_connecting_without_a_listed_group_changes_nothing(on: Office, idp: FakeOidc) -> None:
    _, dev = on.local_user("dev")
    idp.claims["groups"] = ["others"]
    assert error(connect(dev, idp, password="dev-password")) == "no_access"  # noqa: S106
    assert me(dev)["auth_provider"] == "password"


# ---------- Access follows the groups ----------


def test_access_is_worked_out_again_at_each_sign_in(on: Office, idp: FakeOidc) -> None:
    idp.claims["groups"] = ["kubeiq-admins", "kubeiq-viewers"]
    browser, _ = sign_in(on, idp)
    assert me(browser)["role"] == "admin"
    assert browser.get("/api/v1/users").status_code == 200

    idp.claims["groups"] = ["kubeiq-platform"]
    later, _ = sign_in(on, idp)
    for one in (later, browser):  # also in the browser that signed in as an admin
        assert access(one) == ("user", {"Platform": "viewer"})
        assert one.get("/api/v1/users").status_code == 403
    changes = [e["detail"] for e in on.log("auth.sso.access")]
    assert changes == ["OpenID Connect groups: viewer of Platform", "OpenID Connect groups: Admin"]
    sign_in(on, idp)
    assert len(on.log("auth.sso.access")) == 2  # nothing changed, nothing recorded


def test_what_an_admin_set_by_hand_stays(on: Office, idp: FakeOidc) -> None:
    sign_in(on, idp)
    user_id = on.user("alice@acme.io")["id"]
    platform = {
        "name": "Platform",
        "scopes": [{"cluster_id": "platform", "namespaces": []}],
        "members": [{"user_id": user_id, "role": "editor"}],
    }
    path = f"/api/v1/projects/{on.projects['Platform']}"
    assert on.admin.put(path, json=platform).status_code == 200
    browser, _ = sign_in(on, idp)
    assert access(browser) == ("user", {"Shop": "viewer", "Platform": "editor"})

    on.admin.patch(f"/api/v1/users/{user_id}", json={"role": "admin"})
    browser, _ = sign_in(on, idp)
    assert me(browser)["role"] == "admin"
    on.admin.patch(f"/api/v1/users/{user_id}", json={"role": "user"})
    assert me(browser)["role"] == "user"


def test_saving_a_project_does_not_touch_group_members(on: Office, idp: FakeOidc) -> None:
    browser, _ = sign_in(on, idp)
    path = f"/api/v1/projects/{on.projects['Shop']}"
    shop = next(p for p in on.admin.get("/api/v1/projects").json() if p["name"] == "Shop")
    assert shop["members"] == []
    assert [(m["username"], m["role"]) for m in shop["group_members"]] == [
        ("alice@acme.io", "viewer")
    ]
    on.admin.put(path, json={"name": "Shop", "scopes": shop["scopes"], "members": []})
    assert access(browser) == ("user", {"Shop": "viewer"})
    assert on.admin.delete(path).status_code == 204
    assert access(browser) == ("user", {})
    browser, done = sign_in(on, idp)  # the rule still names the project that is gone
    assert done.headers["location"] == "/" and access(browser) == ("user", {})


def test_a_group_admin_cannot_be_demoted_here(on: Office, idp: FakeOidc) -> None:
    idp.claims["groups"] = ["kubeiq-admins"]
    sign_in(on, idp)
    user = on.user("alice@acme.io")
    assert user["role"] == "admin" and user["group_admin"] is True
    refused = on.admin.patch(f"/api/v1/users/{user['id']}", json={"role": "user"})
    assert refused.status_code == 409 and "company group" in refused.json()["detail"]


def test_out_of_every_group_ends_everything(on: Office, idp: FakeOidc) -> None:
    browser, _ = sign_in(on, idp)
    script = token_of(browser)
    user_id = on.user("alice@acme.io")["id"]
    members = [{"user_id": user_id, "role": "editor"}]
    path = f"/api/v1/projects/{on.projects['Platform']}"
    on.admin.put(path, json={"name": "Platform", "scopes": [], "members": members})
    assert script.get("/api/v1/clusters").status_code == 200

    idp.claims["groups"] = ["others"]
    assert error(sign_in(on, idp)[1]) == "no_access"
    assert me(browser) is None
    assert script.get("/api/v1/clusters").status_code == 401
    assert on.log("auth.sso.ended")[0]["target"] == "alice@acme.io"

    idp.claims["groups"] = ["kubeiq-viewers"]  # back again: what was set by hand is still there
    browser, _ = sign_in(on, idp)
    assert access(browser) == ("user", {"Shop": "viewer", "Platform": "editor"})
    assert script.get("/api/v1/clusters").status_code == 200


def test_the_providers_answer_counts_for_a_while(on: Office, idp: FakeOidc) -> None:
    """Nobody tells KubeiQ that someone left, so it asks again: sessions and tokens stop."""
    on.turn_on("oidc", **oidc_settings(idp, recheck_hours=2))
    browser, done = sign_in(on, idp)
    session = next(c for c in done.headers.get_list("set-cookie") if "kubeiq_session" in c)
    assert 7100 < int(session.split("Max-Age=")[1].split(";")[0]) <= 7200
    script = token_of(browser)

    past = datetime.now(UTC) - timedelta(minutes=1)
    db(lambda s: _run(s, update(User).where(User.username != "admin").values(access_until=past)))
    assert me(browser) is None
    assert script.get("/api/v1/clusters").status_code == 401
    sign_in(on, idp)
    assert script.get("/api/v1/clusters").status_code == 200


async def _run(session: Any, statement: Any) -> None:
    await session.execute(statement)
    await session.commit()


# ---------- Limits, licenses and the way back ----------


def test_new_accounts_stay_within_the_plan(
    start: Start, vendor: Vendor, clock: Clock, idp: FakeOidc, monkeypatch: pytest.MonkeyPatch
) -> None:
    office = Office(start, vendor, clock)
    # No license limits users since Free stopped doing so (ADR 0038); a plan source still can.
    monkeypatch.setattr(plan, "max_users", lambda: 4)
    office.turn_on("oidc", **oidc_settings(idp))
    for i in range(3):
        idp.claims = {"sub": f"p{i}", "email": f"p{i}@acme.io"}
        assert me(sign_in(office, idp)[0]) is not None
    idp.claims = {"sub": "p9", "email": "p9@acme.io"}
    assert error(sign_in(office, idp)[1]) == "plan_full"
    assert len(office.names()) == 4
    idp.claims = {"sub": "p0"}  # someone who is in already
    assert me(sign_in(office, idp)[0]) is not None


def test_after_the_license_everyone_gets_in_and_nobody_gets_more(on: Office, idp: FakeOidc) -> None:
    idp.claims["groups"] = ["kubeiq-editors", "kubeiq-platform"]
    sign_in(on, idp)
    on.end_the_license()
    assert [o["id"] for o in on.browser().get("/api/v1/auth/providers").json()["sso"]] == ["oidc"]
    assert access(sign_in(on, idp)[0]) == ("user", {"Shop": "editor", "Platform": "viewer"})

    idp.claims["groups"] = ["kubeiq-admins", "kubeiq-viewers"]  # one up, one down, one away
    assert access(sign_in(on, idp)[0]) == ("user", {"Shop": "viewer"})
    idp.claims["groups"] = ["kubeiq-editors"]
    assert access(sign_in(on, idp)[0]) == ("user", {"Shop": "viewer"})
    idp.claims["groups"] = ["others"]
    assert error(sign_in(on, idp)[1]) == "no_access"

    idp.claims = {"sub": "person-2", "email": "bob@acme.io"}
    assert error(sign_in(on, idp)[1]) == "license"
    _, dev = on.local_user("dev")
    assert dev.post(CONNECT, json={"password": "dev-password"}).status_code == 402


def test_without_a_license_settings_only_turn_it_off(on: Office, idp: FakeOidc) -> None:
    sign_in(on, idp)
    on.end_the_license()
    looser = [on.rule("others", "admin")]
    assert on.put("oidc", **oidc_settings(idp, rules=looser)).status_code == 402
    off = on.put("oidc", **oidc_settings(idp, enabled=False, rules=looser))
    assert off.status_code == 200
    saved = off.json()["providers"]["oidc"]
    assert saved["enabled"] is False and len(saved["rules"]) == 4
    assert off.json()["licensed"] is False
    test = {"settings": oidc_settings(idp)}
    assert on.admin.post("/api/v1/settings/sso/oidc/test", json=test).status_code == 402


def test_an_admin_can_give_anyone_a_password_instead(on: Office, idp: FakeOidc) -> None:
    """The way back when the provider is gone. They keep what they have, and it is theirs."""
    idp.claims["groups"] = ["kubeiq-editors"]
    old, _ = sign_in(on, idp)
    on.end_the_license()
    on.put("oidc", enabled=False)
    assert error(on.browser().get(START)) == "sso_off"

    user = on.user("alice@acme.io")
    reset = on.admin.patch(f"/api/v1/users/{user['id']}", json={"reset_password": True}).json()
    assert reset["auth_provider"] == "password" and me(old) is None
    browser = on.browser()
    body = {"username": "alice@acme.io", "password": reset["password"]}
    assert browser.post(LOGIN, json=body).status_code == 200
    assert access(browser) == ("user", {"Shop": "editor"})

    async def left(session: Any) -> list[Any]:
        return [
            *(await session.scalars(select(ExternalIdentity))).all(),
            *(await session.scalars(select(GroupMembership))).all(),
        ]

    assert db(left) == []


def test_removing_a_user_and_a_reset_leave_nothing(on: Office, idp: FakeOidc) -> None:
    browser, _ = sign_in(on, idp)
    user = on.user("alice@acme.io")
    assert on.admin.delete(f"/api/v1/users/{user['id']}").status_code == 204
    assert me(browser) is None
    again, done = sign_in(on, idp)  # still in the group, so a new account
    assert done.headers["location"] == "/" and on.user("alice@acme.io")["id"] != user["id"]
    reset = on.admin.post("/api/v1/settings/danger/reset", json={"confirm": "reset workspace"})
    assert reset.status_code == 204
    assert me(again) is None and on.names() == ["admin"]


def test_two_first_sign_ins_at_once_make_one_account(on: Office, idp: FakeOidc) -> None:
    from kubeiq.auth.oidc.person import Person
    from kubeiq.db.session import get_sessionmaker
    from kubeiq_ee.sso import accounts, config

    person = Person("oidc", f"oidc:{idp.issuer}", "p", ("x@acme.io",), frozenset({"kubeiq-admins"}))

    async def one() -> str:
        async with get_sessionmaker()() as session:
            provider = await config.load(session, config.Oidc)
            return (await accounts.sign_in(session, provider, person)).id

    async def both() -> list[str]:
        return await asyncio.gather(one(), one())

    first, second = asyncio.run(both())
    assert first == second and len(on.names()) == 2


def test_reasons_are_recorded_for_admins(on: Office, idp: FakeOidc) -> None:
    idp.without = {"groups"}
    sign_in(on, idp)
    assert reason(on) == "The provider sent no groups for this person"
    idp.without, idp.claims = set(), {"groups": ["others"]}
    sign_in(on, idp)
    assert reason(on) == "In none of the groups that may use KubeiQ"


# ---------- Without groups: by invitation (ADR 0039) ----------


def test_with_no_groups_people_are_allowed_by_email(office: Office, idp: FakeOidc) -> None:
    office.turn_on("oidc", **oidc_settings(idp), rules=[])
    assert error(sign_in(office, idp)[1]) == "not_invited"  # their groups mean nothing here
    body = {"email": "alice@acme.io", "role": "viewer", "project_id": office.projects["Shop"]}
    assert office.admin.post("/api/v1/users/invite", json=body).status_code == 201
    assert access(sign_in(office, idp)[0]) == ("user", {"Shop": "viewer"})

    _, dev = office.local_user("dev")
    refused = dev.post(CONNECT, json={"password": "dev-password"})
    assert refused.status_code == 409 and "allowed by email" in refused.json()["detail"]
    assert me(dev) is not None  # and nothing of theirs ended


def test_removing_the_groups_keeps_everyone_and_what_they_have(on: Office, idp: FakeOidc) -> None:
    idp.claims["groups"] = ["kubeiq-editors"]
    assert access(sign_in(on, idp)[0]) == ("user", {"Shop": "editor"})
    on.end_the_license()
    free = oidc_settings(idp, enabled=True, address="http://testserver", client_secret=None)
    cleared = on.admin.put("/api/v1/settings/oidc", json=free | {"rules": []})
    assert cleared.status_code == 200 and cleared.json()["by_groups"] is False

    idp.claims["groups"] = ["others"]  # their groups no longer change anything
    assert access(sign_in(on, idp)[0]) == ("user", {"Shop": "editor"})
    idp.claims = {"sub": "person-2", "email": "bob@acme.io"}
    assert error(sign_in(on, idp)[1]) == "not_invited"


def test_an_admin_by_group_can_be_demoted_once_the_groups_are_gone(
    on: Office, idp: FakeOidc
) -> None:
    idp.claims["groups"] = ["kubeiq-admins"]
    assert access(sign_in(on, idp)[0])[0] == "admin"
    users = on.admin.get("/api/v1/users").json()["users"]
    alice = next(u for u in users if u["group_admin"])
    demote = {"role": "user"}
    assert on.admin.patch(f"/api/v1/users/{alice['id']}", json=demote).status_code == 409

    cleared = on.put("oidc", **oidc_settings(idp, rules=[]))  # with a license, through ee's form
    assert cleared.status_code == 200, cleared.text
    users = on.admin.get("/api/v1/users").json()["users"]
    now = next(u for u in users if u["id"] == alice["id"])
    assert (now["role"], now["group_admin"]) == ("admin", False)  # theirs, as if set by hand
    assert on.admin.patch(f"/api/v1/users/{alice['id']}", json=demote).status_code == 200
    assert access(sign_in(on, idp)[0])[0] == "user"


def test_a_first_sign_in_that_waits_is_nobody_where_groups_decide(
    office: Office, idp: FakeOidc
) -> None:
    """Taking an admin invitation and then being put in a group must not get around the admin
    who has to confirm it."""
    office.turn_on("oidc", **oidc_settings(idp), rules=[])
    body = {"email": "alice@acme.io", "role": "admin"}
    assert office.admin.post("/api/v1/users/invite", json=body).status_code == 201
    assert error(sign_in(office, idp)[1]) == "pending"
    office.turn_on("oidc", **oidc_settings(idp))  # groups decide from now on
    idp.claims["groups"] = ["kubeiq-admins"]
    assert error(sign_in(office, idp)[1]) == "pending"
