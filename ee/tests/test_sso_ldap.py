"""LDAP and Active Directory, over a real connection to a small directory on this machine."""

import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from fake_certs import Certificate
from fake_ldap import BASE, SERVICE_DN, SERVICE_PASSWORD, FakeLdap
from kubeiq.auth import deps, two_factor
from kubeiq_ee.sso import directory
from office import LOGIN, Office, access, db, me

SIGN_IN = "/api/v1/auth/sso/ldap/login"
ALICE = b"\x01" * 16
WRONG = "Wrong username or password"


@pytest.fixture
def ldap() -> Iterator[FakeLdap]:
    fake = FakeLdap()
    yield fake
    fake.close()


def settings(ldap: FakeLdap, **more: Any) -> dict[str, Any]:
    return {
        "directory": "ad",
        "host": "localhost",
        "port": ldap.port,
        "ca_certificate": ldap.certificate.pem,
        "bind_dn": SERVICE_DN,
        "bind_password": SERVICE_PASSWORD,
        "base_dn": BASE,
    } | more


def turn_on(office: Office, ldap: FakeLdap, **more: Any) -> None:
    """Alice is in the viewers group, which rules know by its full name."""
    alice = ldap.person("alice", "alice-secret", ALICE)
    viewers = ldap.group("viewers", alice.dn)
    office.turn_on(
        "ldap", **settings(ldap) | {"rules": [office.rule(viewers, "viewer", "Shop")]} | more
    )


@pytest.fixture
def on(office: Office, ldap: FakeLdap) -> Office:
    turn_on(office, ldap)
    return office


def sign_in(office: Office, name: str, password: str) -> tuple[TestClient, Any]:
    browser = office.browser()
    return browser, browser.post(SIGN_IN, json={"username": name, "password": password})


def test_the_directory_password_opens_kubeiq(on: Office, ldap: FakeLdap) -> None:
    browser, done = sign_in(on, "Alice", "alice-secret")
    assert done.status_code == 200, done.text
    assert done.json()["username"] == "alice@acme.io"
    assert me(browser)["auth_provider"] == "ldap"
    assert access(browser) == ("user", {"Shop": "viewer"})
    assert all(encrypted for _, _, encrypted in ldap.binds)
    offered = on.browser().get("/api/v1/auth/providers").json()["sso"]
    assert [(o["id"], o["form"]) for o in offered] == [("ldap", True)]
    # The normal form never sends anything to the directory.
    ldap.binds.clear()
    body = {"username": "alice@acme.io", "password": "alice-secret"}
    assert on.browser().post(LOGIN, json=body).status_code == 401
    assert ldap.binds == []


def test_wrong_and_unknown_look_the_same(on: Office) -> None:
    for name, password in (("alice", "nope"), ("nobody", "alice-secret")):
        browser, done = sign_in(on, name, password)
        assert (done.status_code, done.json()["detail"]) == (401, WRONG)
        assert me(browser) is None


def test_an_empty_password_is_never_a_sign_in(on: Office, ldap: FakeLdap) -> None:
    """The directory answers "success" to a name without a password (RFC 4513, 5.1.2)."""
    assert ldap._bind("anyone", "") == 0
    for password in ("", "\0", "\0abc", "   "):
        browser, done = sign_in(on, "alice", password)
        assert done.status_code in (401, 422)
        assert me(browser) is None
    assert not [b for b in ldap.binds if b[0] != SERVICE_DN]


def test_a_name_cannot_change_the_search(on: Office, ldap: FakeLdap) -> None:
    for name in ("*", "a*", "alice)(uid=*", "*)(|(uid=*", "alice\0", "\\61lice"):
        _, done = sign_in(on, name, "alice-secret")
        assert done.status_code == (422 if "\0" in name else 401), name
    assert not [b for b in ldap.binds if b[0] != SERVICE_DN]


def test_a_distinguished_name_with_special_characters(office: Office, ldap: FakeLdap) -> None:
    """The person's own DN goes into the group search. It must not widen it."""
    star = ldap.person("star", "star-secret", b"\x02" * 16, dn=f"cn=*,ou=people,{BASE}")
    odd = ldap.person("odd", "odd-secret", b"\x03" * 16, dn=f"cn=Smith (Ext) *,ou=people,{BASE}")
    turn_on(office, ldap)
    assert sign_in(office, "star", "star-secret")[1].status_code == 403
    viewers = next(e for e in ldap.entries if e.dn.startswith("cn=viewers"))
    viewers.attributes["member"].append(odd.dn.encode())
    assert sign_in(office, "odd", "odd-secret")[1].status_code == 200
    assert star.dn != odd.dn


def test_two_people_with_one_name_is_no_sign_in(on: Office, ldap: FakeLdap) -> None:
    ldap.person("alice", "other-secret", b"\x09" * 16, dn=f"uid=alice,ou=guests,{BASE}")
    for password in ("alice-secret", "other-secret"):
        assert sign_in(on, "alice", password)[1].status_code == 403


def test_groups_in_groups_count_in_active_directory(office: Office, ldap: FakeLdap) -> None:
    bob = ldap.person("bob", "bob-secret", b"\x04" * 16)
    team = ldap.group("team", bob.dn)
    everyone = ldap.group("everyone", team)
    ldap.group("loop", "cn=loop,ou=groups," + BASE)
    turn_on(office, ldap, rules=[office.rule(everyone.upper(), "editor", "Platform")])
    browser, done = sign_in(office, "bob", "bob-secret")
    assert done.status_code == 200, done.text
    assert access(browser) == ("user", {"Platform": "editor"})


def test_a_group_of_the_same_name_elsewhere_does_not_count(on: Office, ldap: FakeLdap) -> None:
    mallory = ldap.person("mallory", "mallory-secret", b"\x05" * 16)
    fake = ldap.group("viewers", mallory.dn)
    ldap.entries[-1].dn = fake.replace("ou=groups", "ou=self-service")
    assert sign_in(on, "mallory", "mallory-secret")[1].status_code == 403


def test_other_directories_use_their_own_id_and_direct_groups(
    office: Office, ldap: FakeLdap
) -> None:
    turn_on(office, ldap, directory="ldap", login_attribute="uid")
    browser, done = sign_in(office, "alice", "alice-secret")
    assert done.status_code == 200, done.text
    assert access(browser) == ("user", {"Shop": "viewer"})


# ---------- The connection ----------


def test_starttls_comes_before_any_password(office: Office) -> None:
    ldap = FakeLdap(starttls=True)
    try:
        turn_on(office, ldap, security="starttls")
        assert sign_in(office, "alice", "alice-secret")[1].status_code == 200
        assert ldap.binds and all(encrypted for _, _, encrypted in ldap.binds)
        ldap.binds.clear()
        ldap.offers_starttls = False  # someone in between takes the offer away
        assert sign_in(office, "alice", "alice-secret")[1].status_code == 503
        assert ldap.binds == []
    finally:
        ldap.close()


@pytest.mark.parametrize("starttls", [False, True])
@pytest.mark.parametrize("problem", ["another authority", "another name"])
def test_no_password_goes_to_a_server_with_the_wrong_certificate(
    office: Office, starttls: bool, problem: str
) -> None:
    mine = Certificate("ldap.evil.test" if problem == "another name" else "localhost")
    ldap = FakeLdap(certificate=mine, starttls=starttls)
    try:
        trusted = mine.pem if problem == "another name" else Certificate().pem
        security = "starttls" if starttls else "ldaps"
        turn_on(office, ldap, ca_certificate=trusted, security=security)
        assert sign_in(office, "alice", "alice-secret")[1].status_code == 503
        assert ldap.binds == []
        assert "certificate" in office.log("auth.login", ok=False)[0]["detail"]
    finally:
        ldap.close()


def test_trouble_in_the_directory_takes_no_access_away(on: Office, ldap: FakeLdap) -> None:
    browser, _ = sign_in(on, "alice", "alice-secret")
    for code in (3, 51, 52, 1):  # too slow, busy, unavailable, its own mistake
        ldap.fail_searches = code
        assert sign_in(on, "alice", "alice-secret")[1].status_code == 503
    assert access(browser) == ("user", {"Shop": "viewer"})


def test_a_directory_that_does_not_answer(office: Office, monkeypatch: pytest.MonkeyPatch) -> None:
    import socket

    monkeypatch.setattr(directory, "TIMEOUT", 0.5)
    silent = socket.create_server(("127.0.0.1", 0))
    try:
        rules = [office.rule("cn=x", "admin")]
        body = settings(FakeLdap(), port=silent.getsockname()[1], rules=rules)
        office.turn_on("ldap", **body)
        assert sign_in(office, "alice", "alice-secret")[1].status_code == 503
    finally:
        silent.close()


# ---------- Guessing ----------


def test_attempts_are_limited_like_every_sign_in(on: Office, ldap: FakeLdap) -> None:
    for _ in range(5):
        assert sign_in(on, "alice", "guess")[1].status_code == 401
    ldap.binds.clear()
    assert sign_in(on, "alice", "alice-secret")[1].status_code == 429
    assert ldap.binds == []
    # One count per name for both forms.
    assert on.browser().post(LOGIN, json={"username": "alice", "password": "x"}).status_code == 429


def test_another_spelling_gives_no_more_guesses(office: Office, ldap: FakeLdap) -> None:
    turn_on(office, ldap)
    spellings = ["alice", "ALICE", " alice"]
    deps.throttle._failures.clear()
    alice = ldap.entries[0]
    for i in range(5):  # a directory may know someone under many names
        alice.attributes["sAMAccountName"].append(f"alice.{i}".encode())
        spellings.append(f"alice.{i}")
    codes = [sign_in(office, name, "guess")[1].status_code for name in reversed(spellings)]
    assert codes == [401] * 5 + [429] * 3


# ---------- Who it is ----------


def test_the_directory_id_decides_not_the_name(on: Office, ldap: FakeLdap) -> None:
    first, _ = sign_in(on, "alice", "alice-secret")
    # Alice leaves; later another Alice gets her name, her email and her DN.
    ldap.entries.pop(0)
    second = ldap.person("alice", "second-secret", b"\x07" * 16)
    assert second.dn == f"uid=alice,ou=people,{BASE}"
    browser, done = sign_in(on, "alice", "second-secret")
    assert done.status_code == 403
    assert "exists already" in done.json()["detail"]
    assert me(browser) is None
    assert me(first)["username"] == "alice@acme.io"


def test_someone_who_is_renamed_stays_themselves(on: Office, ldap: FakeLdap) -> None:
    sign_in(on, "alice", "alice-secret")
    entry, viewers = ldap.entries[0], ldap.entries[1]
    entry.dn = f"uid=alice.new,ou=people,{BASE}"
    entry.attributes |= {"sAMAccountName": [b"alice.new"], "mail": [b"alice.new@acme.io"]}
    viewers.attributes["member"] = [entry.dn.encode()]
    browser, done = sign_in(on, "alice.new", "alice-secret")
    assert done.status_code == 200
    assert me(browser)["username"] == "alice@acme.io"
    assert len(on.names()) == 2


# ---------- Two-factor (ADR 0022) ----------


def test_required_two_factor_covers_directory_users(
    on: Office, monkeypatch: pytest.MonkeyPatch
) -> None:
    """They type a password into KubeiQ and the directory asks for nothing else."""
    monkeypatch.setattr(two_factor, "current_step", lambda: 60_000_000)
    on.admin.put("/api/v1/settings/two-factor", json={"required": True})
    browser, done = sign_in(on, "alice", "alice-secret")
    assert done.json()["two_factor_setup"] is True
    assert browser.get("/api/v1/clusters").status_code == 403

    mine = "/api/v1/me/two-factor"
    assert browser.get(mine).json()["available"] is True
    assert browser.post(f"{mine}/setup", json={"password": "wrong"}).status_code == 400
    setup = browser.post(f"{mine}/setup", json={"password": "alice-secret"})
    assert setup.status_code == 200, setup.text
    code = two_factor.code_at(setup.json()["secret"], 60_000_000)
    assert browser.post(f"{mine}/confirm", json={"code": code}).status_code == 200
    assert browser.get("/api/v1/clusters").status_code == 200

    monkeypatch.setattr(two_factor, "current_step", lambda: 60_000_002)
    again, done = sign_in(on, "alice", "alice-secret")
    assert (done.status_code, done.json()) == (202, {"two_factor_required": True})
    assert me(again) is None
    code = two_factor.code_at(setup.json()["secret"], 60_000_002)
    assert again.post("/api/v1/auth/login/code", json={"code": code}).status_code == 200
    assert access(again) == ("user", {"Shop": "viewer"})


def test_no_password_reaches_a_log_or_the_database(
    on: Office, capfd: pytest.CaptureFixture[str]
) -> None:
    sign_in(on, "alice", "alice-secret")
    sign_in(on, "alice", "a-wrong-guess")
    out = "".join(capfd.readouterr()) + json.dumps(on.admin.get("/api/v1/audit").json())
    from kubeiq.settings import repository

    stored = db(lambda session: repository.get_value(session, "sso_ldap"))
    for secret in ("alice-secret", "a-wrong-guess", SERVICE_PASSWORD):
        assert secret not in out + json.dumps(stored)
