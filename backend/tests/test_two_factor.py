"""Two-factor sign-in: the happy path, and the ways someone would try to get around it."""

import asyncio
import base64
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from kubeiq.api.v1.auth import CODE_PATH
from kubeiq.auth import deps, repository, two_factor
from kubeiq.auth.deps import COOKIE
from kubeiq.auth.two_factor import CHALLENGE_COOKIE
from kubeiq.db.migrate import alembic_config
from kubeiq.db.models import AuthSession, BackupCode, SignInChallenge, TwoFactor, User
from kubeiq.db.session import get_sessionmaker
from kubeiq.main import create_app
from kubeiq.settings import crypto
from tests.conftest import AUTH, MASTER_KEY
from tests.database import database_url
from tests.test_google_signin import enable as enable_google
from tests.test_google_signin import sign_in as google_sign_in

ME = "/api/v1/auth/me"
LOGIN = "/api/v1/auth/login"
CODE = "/api/v1/auth/login/code"
MINE = "/api/v1/me/two-factor"
POLICY = "/api/v1/settings/two-factor"


class Clock:
    """The time the server sees, in 30-second steps."""

    def __init__(self) -> None:
        self.step = 60_000_000


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(two_factor, "current_step", lambda: clock.step)
    for throttle in (deps.throttle, deps.password_checks):
        throttle._failures.clear()
    return clock


def db[T](work: Callable[[AsyncSession], Awaitable[T]]) -> T:
    async def run() -> T:
        async with get_sessionmaker()() as session:
            return await work(session)

    return asyncio.run(run())


def add_user(client: TestClient, name: str) -> str:
    body = {"username": name, "password": f"{name}-password"}
    response = client.post("/api/v1/users", json=body)
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def step_one(client: TestClient, name: str, password: str | None = None) -> tuple[TestClient, Any]:
    browser = TestClient(client.app)
    body = {"username": name, "password": password or f"{name}-password"}
    return browser, browser.post(LOGIN, json=body)


class Person:
    """A user with two-factor on, their authenticator app and a signed-in browser."""

    def __init__(self, client: TestClient, clock: Clock, name: str = "dev") -> None:
        self.client, self.clock, self.name = client, clock, name
        self.password = f"{name}-password"
        self.id = add_user(client, name)
        self.browser, _ = step_one(client, name)
        self.enroll()

    def enroll(self) -> None:
        setup = self.browser.post(f"{MINE}/setup", json={"password": self.password})
        assert setup.status_code == 200, setup.text
        self.secret = str(setup.json()["secret"])
        done = self.browser.post(f"{MINE}/confirm", json={"code": self.code()})
        assert done.status_code == 200, done.text
        self.setup_code = self.code()
        self.backup: list[str] = done.json()["codes"]
        self.clock.step += 1  # the next code is a new one

    def code(self, drift: int = 0) -> str:
        return two_factor.code_at(self.secret, self.clock.step + drift)

    def wrong(self) -> str:
        near = {self.code(d) for d in (-1, 0, 1)}
        return next(c for c in ("000000", "111111", "222222", "333333") if c not in near)

    def step_one(self) -> TestClient:
        browser, response = step_one(self.client, self.name, self.password)
        assert response.status_code == 202, response.text
        return browser


@pytest.fixture
def dev(client: TestClient, clock: Clock) -> Person:
    return Person(client, clock)


def enter(browser: TestClient, code: str) -> int:
    return browser.post(CODE, json={"code": code}).status_code


def audit(client: TestClient) -> list[tuple[str, bool, str | None]]:
    return [(e["action"], e["ok"], e["detail"]) for e in client.get("/api/v1/audit").json()]


# The code itself


def test_codes_match_rfc_6238() -> None:
    """Appendix B, SHA-1. The RFC prints 8 digits; the last 6 are the 6-digit code."""
    secret = base64.b32encode(b"12345678901234567890").decode()
    vectors = {
        59: "94287082",
        1111111109: "07081804",
        1111111111: "14050471",
        1234567890: "89005924",
        2000000000: "69279037",
        20000000000: "65353130",
    }
    for seconds, digits in vectors.items():
        assert two_factor.code_at(secret, seconds // 30) == digits[-6:]


# Turning it on


def test_setup_needs_the_password_and_the_first_code(client: TestClient, clock: Clock) -> None:
    add_user(client, "dev")
    browser, _ = step_one(client, "dev")
    assert browser.get(MINE).json()["enabled"] is False
    assert browser.post(f"{MINE}/setup", json={"password": "nope"}).status_code == 400
    assert browser.post(f"{MINE}/confirm", json={"code": "123456"}).status_code == 409

    setup = browser.post(f"{MINE}/setup", json={"password": "dev-password"})
    assert setup.headers["cache-control"] == "no-store"
    secret, qr = setup.json()["secret"], setup.json()["qr"]
    assert len(base64.b32decode(secret)) == 20
    assert len(qr) == len(qr[0]) >= 21 and set("".join(qr)) == {"0", "1"}

    wrong = two_factor.code_at(secret, clock.step + 5)
    assert browser.post(f"{MINE}/confirm", json={"code": wrong}).status_code == 400
    assert browser.get(MINE).json()["enabled"] is False
    assert step_one(client, "dev")[1].status_code == 200  # an unfinished setup asks for nothing

    good = {"code": two_factor.code_at(secret, clock.step)}
    done = browser.post(f"{MINE}/confirm", json=good)
    assert len(set(done.json()["codes"])) == 10
    state = browser.get(MINE).json()
    assert (state["enabled"], state["backup_codes_left"]) == (True, 10)
    assert browser.post(f"{MINE}/confirm", json=good).status_code == 409
    assert browser.post(f"{MINE}/setup", json={"password": "dev-password"}).status_code == 409
    assert ("auth.two_factor.on", True, None) in audit(client)


def test_an_open_setup_expires(client: TestClient, clock: Clock) -> None:
    add_user(client, "dev")
    browser, _ = step_one(client, "dev")
    secret = browser.post(f"{MINE}/setup", json={"password": "dev-password"}).json()["secret"]

    async def age(session: AsyncSession) -> None:
        past = datetime.now(UTC) - two_factor.SETUP_WITHIN - timedelta(seconds=1)
        await session.execute(update(TwoFactor).values(created_at=past))
        await session.commit()

    db(age)
    code = two_factor.code_at(secret, clock.step)
    assert browser.post(f"{MINE}/confirm", json={"code": code}).status_code == 409


def test_secrets_are_encrypted_or_hashed_and_never_shown_again(
    client: TestClient, dev: Person
) -> None:
    async def stored(session: AsyncSession) -> tuple[str, list[str]]:
        secret = (await session.scalars(select(TwoFactor.secret))).one()
        return secret, list(await session.scalars(select(BackupCode.code_hash)))

    secret, hashes = db(stored)
    assert dev.secret not in secret and crypto.decrypt(secret) == dev.secret
    plain = dev.backup[0].replace("-", "")
    assert len(plain) == 16 and len(hashes) == 10
    assert repository.token_hash(plain) in hashes and plain not in hashes

    for path in (MINE, ME):
        text = dev.browser.get(path).text
        assert dev.secret not in text and dev.backup[0] not in text
    users = client.get("/api/v1/users")
    assert dev.secret not in users.text
    assert {u["username"]: u["two_factor"] for u in users.json()["users"]} == {
        "admin": False,
        "dev": True,
    }
    log = client.get("/api/v1/audit").text
    assert dev.secret not in log and dev.backup[0] not in log


def test_turning_it_on_ends_the_users_other_sessions(client: TestClient, clock: Clock) -> None:
    add_user(client, "dev")
    other, _ = step_one(client, "dev")
    dev = Person.__new__(Person)
    dev.client, dev.clock, dev.name, dev.password = client, clock, "dev", "dev-password"
    dev.browser, _ = step_one(client, "dev")
    dev.enroll()
    assert other.get(ME).status_code == 401  # it was opened with the password alone
    assert dev.browser.get(ME).status_code == 200


def test_password_guesses_in_a_session_are_limited(client: TestClient, dev: Person) -> None:
    body = {"password": "nope", "code": dev.code()}
    codes = [dev.browser.post(f"{MINE}/off", json=body).status_code for _ in range(6)]
    assert codes == [400] * 5 + [429]
    right = {"password": dev.password, "code": dev.code()}
    assert dev.browser.post(f"{MINE}/off", json=right).status_code == 429
    change = {"current": dev.password, "new": "another-password"}
    assert dev.browser.post("/api/v1/auth/password", json=change).status_code == 429


# Signing in


def test_sign_in_takes_two_steps(client: TestClient, dev: Person) -> None:
    browser, first = step_one(client, "dev")
    assert first.status_code == 202
    assert first.json() == {"two_factor_required": True}  # and nothing about the account
    assert COOKIE not in browser.cookies
    cookie = first.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and f"path={CODE_PATH}" in cookie
    assert browser.get(ME).status_code == 401

    second = browser.post(CODE, json={"code": f" {dev.code()[:3]} {dev.code()[3:]} "})
    assert second.status_code == 200
    assert second.json()["username"] == "dev"
    assert browser.get(ME).status_code == 200
    assert CHALLENGE_COOKIE not in browser.cookies
    log = audit(client)
    assert ("auth.two_factor.asked", True, None) in log
    assert ("auth.login", True, "two-factor code") in log


def test_step_two_cannot_be_skipped(client: TestClient, dev: Person) -> None:
    browser = dev.step_one()
    challenge = browser.cookies[CHALLENGE_COOKIE]
    assert browser.get("/api/v1/clusters").status_code == 401
    # The first step's cookie is not a session and not a key.
    assert client_with(client, {COOKIE: challenge}).get(ME).status_code == 401
    bearer = TestClient(client.app, headers={"Authorization": f"Bearer {challenge}"})
    assert bearer.get(ME).status_code == 401
    # Nor is a code any use without the first step, or a session cookie in its place.
    assert enter(TestClient(client.app), dev.code()) == 401
    session = dev.browser.cookies[COOKIE]
    assert enter(client_with(client, {CHALLENGE_COOKIE: session}), dev.code()) == 401
    assert enter(client_with(client, {CHALLENGE_COOKIE: "made-up"}), dev.code()) == 401


def client_with(client: TestClient, cookies: dict[str, str]) -> TestClient:
    return TestClient(client.app, cookies=cookies)


def test_a_code_works_once(client: TestClient, dev: Person, clock: Clock) -> None:
    clock.step -= 1
    assert enter(dev.step_one(), dev.setup_code) == 400  # the code that turned it on
    clock.step += 1
    earlier, code = dev.code(-1), dev.code()
    assert enter(dev.step_one(), code) == 200
    # Someone who saw it types it in a moment later, still within its 30 seconds.
    replay = dev.step_one()
    refused = replay.post(CODE, json={"code": code})
    assert refused.status_code == 400
    wrong = replay.post(CODE, json={"code": dev.wrong()})
    assert refused.json() == wrong.json()  # the answer does not say it was a real one
    assert enter(replay, earlier) == 400  # nor an unused code from before it
    clock.step += 1
    assert enter(replay, dev.code()) == 200


def test_a_code_used_to_sign_in_does_not_turn_two_factor_off(
    client: TestClient, dev: Person
) -> None:
    code = dev.code()
    browser = dev.step_one()
    assert enter(browser, code) == 200
    body = {"password": dev.password, "code": code}
    assert browser.post(f"{MINE}/off", json=body).status_code == 400
    assert browser.post(f"{MINE}/backup-codes", json=body).status_code == 400


def test_a_backup_code_works_once(client: TestClient, dev: Person) -> None:
    first, second = dev.backup[:2]
    assert enter(dev.step_one(), first) == 200
    assert enter(dev.step_one(), first) == 400
    assert enter(dev.step_one(), second.upper().replace("-", " ")) == 200
    assert dev.browser.get(MINE).json()["backup_codes_left"] == 8
    assert ("auth.login", True, "backup code, 9 left") in audit(client)


def test_a_challenge_is_used_once_and_belongs_to_the_newest_attempt(
    client: TestClient, dev: Person, clock: Clock
) -> None:
    browser = dev.step_one()
    challenge = browser.cookies[CHALLENGE_COOKIE]
    assert enter(browser, dev.code()) == 200
    clock.step += 1
    assert enter(client_with(client, {CHALLENGE_COOKIE: challenge}), dev.code()) == 401

    browser = dev.step_one()
    older = browser.cookies[CHALLENGE_COOKIE]
    browser.post(LOGIN, json={"username": "dev", "password": dev.password})
    assert browser.cookies[CHALLENGE_COOKIE] != older
    assert enter(client_with(client, {CHALLENGE_COOKIE: older}), dev.code()) == 401


def test_a_challenge_expires(client: TestClient, dev: Person) -> None:
    browser = dev.step_one()

    async def age(session: AsyncSession) -> None:
        row = (await session.scalars(select(SignInChallenge))).one()
        assert timedelta(0) < row.expires_at - datetime.now(UTC) <= timedelta(minutes=5)
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        await session.commit()

    db(age)
    assert enter(browser, dev.code()) == 401


def test_users_cannot_be_swapped_between_the_steps(
    client: TestClient, dev: Person, clock: Clock
) -> None:
    mallory = Person(client, clock, "mallory")
    # Mallory knows dev's password and has a working second factor of her own.
    as_dev = dev.step_one()
    assert enter(as_dev, mallory.code()) == 400
    assert enter(as_dev, mallory.backup[0]) == 400
    # Her own first step with dev named in the second signs in as herself.
    own = mallory.step_one()
    named = own.post(CODE, json={"code": mallory.code(), "username": "dev", "user_id": dev.id})
    assert named.json()["username"] == "mallory"
    assert enter(mallory.step_one(), dev.code()) == 400


def test_wrong_codes_are_limited_across_new_sign_ins_and_restarts(
    client: TestClient, dev: Person
) -> None:
    for _ in range(3):
        assert enter(dev.step_one(), dev.wrong()) == 400  # a new sign-in each time
    deps.throttle._failures.clear()  # what a restart forgets
    with TestClient(create_app(), headers=AUTH) as restarted:
        dev.client = restarted
        browser = dev.step_one()
        assert [enter(browser, dev.wrong()) for _ in range(3)] == [400, 400, 429]
        locked = dev.step_one().post(CODE, json={"code": dev.code()})  # the right code now
        assert locked.status_code == 429 and "5 minutes" in locked.json()["detail"]
        assert enter(dev.step_one(), dev.backup[0]) == 429
        # In a session too: it is one count per user.
        body = {"password": dev.password, "code": dev.code()}
        assert dev.browser.post(f"{MINE}/off", json=body).status_code == 429
        add_user(restarted, "bob")
        assert step_one(restarted, "bob")[1].status_code == 200
        log = audit(restarted)
    assert ("auth.login", False, "Wrong two-factor code, 5 in a row") in log


def test_a_lock_ends_and_grows_with_more_wrong_codes(client: TestClient, dev: Person) -> None:
    async def unlock(session: AsyncSession) -> timedelta:
        row = (await session.scalars(select(TwoFactor))).one()
        assert row.locked_until is not None
        left = row.locked_until - datetime.now(UTC)
        row.locked_until = datetime.now(UTC) - timedelta(seconds=1)
        await session.commit()
        return left

    for _ in range(5):
        assert enter(dev.step_one(), dev.wrong()) == 400
    minutes = []
    for _ in range(5):
        minutes.append(round(db(unlock).total_seconds() / 60))
        browser = dev.step_one()
        assert enter(browser, dev.wrong()) == 400  # one try, then locked again
        assert enter(browser, dev.code()) == 429
    assert minutes == [5, 10, 20, 40, 60]
    db(unlock)
    assert enter(dev.step_one(), dev.code()) == 200
    assert enter(dev.step_one(), dev.wrong()) == 400  # a right code clears the count
    assert enter(dev.step_one(), dev.backup[0]) == 200


def test_parallel_guesses_and_replays_gain_nothing(client: TestClient, dev: Person) -> None:
    async def attempt(code: str) -> str:
        async with get_sessionmaker()() as session:
            try:
                return "ok" if (await two_factor.check_code(session, dev.id, code)).ok else "no"
            except two_factor.LockedError:
                return "locked"

    async def together(code: str, times: int) -> list[str]:
        return list(await asyncio.gather(*(attempt(code) for _ in range(times))))

    same = asyncio.run(together(dev.code(), 4))
    assert same.count("ok") == 1
    backup = asyncio.run(together(dev.backup[0], 4))
    assert backup.count("ok") <= 1

    async def clear(session: AsyncSession) -> None:
        await session.execute(update(TwoFactor).values(failures=0, locked_until=None))
        await session.commit()

    db(clear)
    guesses = asyncio.run(together(dev.wrong(), 25))
    assert guesses.count("no") <= two_factor.MAX_FAILURES
    assert guesses.count("ok") == 0


def test_a_phone_may_be_one_step_off(client: TestClient, dev: Person, clock: Clock) -> None:
    clock.step += 10
    for drift in (-2, 2):
        assert enter(dev.step_one(), dev.code(drift)) == 400
    assert enter(dev.step_one(), dev.code(-1)) == 200
    assert enter(dev.step_one(), dev.code(1)) == 200


def test_odd_codes_are_just_wrong(client: TestClient, dev: Person) -> None:
    assert enter(dev.step_one(), "\u0661\u0662\u0663\u0664\u0665\u0666") == 400
    assert enter(dev.step_one(), "- -") == 400
    assert enter(dev.step_one(), "") == 422
    assert enter(dev.step_one(), "1" * 65) == 422


def test_a_changed_encryption_key_does_not_open_the_door(
    client: TestClient, dev: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_: str) -> str:
        raise crypto.SecretError("changed")

    monkeypatch.setattr(two_factor, "decrypt", broken)
    assert enter(dev.step_one(), dev.code()) == 400
    assert enter(dev.step_one(), dev.backup[0]) == 200


# Turning it off, and what does not


def test_new_backup_codes_and_turning_off_need_password_and_code(
    client: TestClient, dev: Person, clock: Clock
) -> None:
    for path in ("backup-codes", "off"):
        url = f"{MINE}/{path}"
        assert dev.browser.post(url, json={"password": dev.password}).status_code == 422
        assert dev.browser.post(url, json={"code": dev.code()}).status_code == 422
        for body in (
            {"password": "nope", "code": dev.code()},
            {"password": dev.password, "code": dev.wrong()},
        ):
            assert dev.browser.post(url, json=body).status_code == 400

    renew = {"password": dev.password, "code": dev.code()}
    renewed = dev.browser.post(f"{MINE}/backup-codes", json=renew).json()["codes"]
    assert not set(renewed) & set(dev.backup)
    assert enter(dev.step_one(), dev.backup[0]) == 400
    waiting = dev.step_one()
    off = {"password": dev.password, "code": renewed[0]}  # a backup code will do
    assert dev.browser.post(f"{MINE}/off", json=off).status_code == 204
    assert dev.browser.get(MINE).json()["enabled"] is False
    assert enter(waiting, renewed[1]) == 401
    assert step_one(client, "dev")[1].status_code == 200
    log = audit(client)
    assert ("auth.two_factor.backup_codes", True, None) in log
    assert ("auth.two_factor.off", True, None) in log
    assert ("auth.two_factor.off", False, "Wrong two-factor code, 2 in a row") in log


def test_a_new_password_keeps_two_factor_on(client: TestClient, dev: Person) -> None:
    waiting = dev.step_one()
    change = {"current": dev.password, "new": "second-password"}
    assert dev.browser.post("/api/v1/auth/password", json=change).status_code == 204
    assert enter(waiting, dev.code()) == 401  # it passed the first step with the old password
    dev.password = "second-password"  # noqa: S105
    waiting = dev.step_one()

    reset = client.patch(f"/api/v1/users/{dev.id}", json={"reset_password": True}).json()
    assert reset["two_factor"] is True
    assert enter(waiting, dev.code()) == 401
    dev.password = reset["password"]
    assert enter(dev.step_one(), dev.code()) == 200


def test_an_admin_resets_a_lost_device(client: TestClient, dev: Person) -> None:
    created = dev.browser.post("/api/v1/me/tokens", json={"name": "ci"}).json()
    waiting = dev.step_one()
    url = f"/api/v1/users/{dev.id}/two-factor"
    assert dev.browser.delete(url).status_code == 403  # not a user's business, own row included
    assert client.delete(url).status_code == 204
    assert dev.browser.get(ME).status_code == 401
    assert enter(waiting, dev.code()) == 401
    assert client.delete(url).status_code == 409
    assert client.delete("/api/v1/users/nobody/two-factor").status_code == 404

    entry = client.get("/api/v1/audit").json()[0]
    assert (entry["action"], entry["username"], entry["target"]) == (
        "user.two_factor.reset",
        "admin",
        "dev",
    )
    assert step_one(client, "dev")[1].status_code == 200  # the password alone, until set up again
    token = TestClient(client.app, headers={"Authorization": f"Bearer {created['token']}"})
    assert token.get(ME).status_code == 200


def test_an_admin_cannot_skip_the_code_for_themselves(client: TestClient, dev: Person) -> None:
    client.patch(f"/api/v1/users/{dev.id}", json={"role": "admin"})
    assert dev.browser.delete(f"/api/v1/users/{dev.id}/two-factor").status_code == 400
    assert dev.browser.get(MINE).json()["enabled"] is True


def test_removing_a_user_removes_everything(client: TestClient, dev: Person) -> None:
    dev.step_one()
    assert client.delete(f"/api/v1/users/{dev.id}").status_code == 204

    async def left(session: AsyncSession) -> int:
        models = (TwoFactor, BackupCode, SignInChallenge)
        return sum([len((await session.execute(select(m))).all()) for m in models])

    assert db(left) == 0


# Who is not asked


def test_the_master_key_always_gets_in(client: TestClient) -> None:
    assert client.put(POLICY, json={"required": True}).status_code == 200
    browser, response = step_one(client, "admin", MASTER_KEY)
    assert response.status_code == 200 and response.json()["two_factor_setup"] is False
    assert browser.get("/api/v1/users").status_code == 200
    state = browser.get(MINE).json()
    assert (state["available"], state["enabled"]) == (False, False)
    refused = browser.post(f"{MINE}/setup", json={"password": MASTER_KEY})
    assert refused.status_code == 400 and "master key" in refused.json()["detail"]
    assert client.post(f"{MINE}/setup", json={"password": MASTER_KEY}).status_code == 400


def test_api_tokens_keep_working_and_cannot_manage_two_factor(
    client: TestClient, dev: Person
) -> None:
    created = dev.browser.post("/api/v1/me/tokens", json={"name": "ci"}).json()
    client.put(POLICY, json={"required": True})
    token = TestClient(client.app, headers={"Authorization": f"Bearer {created['token']}"})
    assert token.get(ME).json()["username"] == "dev"
    assert token.get(MINE).status_code == 403
    body = {"password": dev.password, "code": dev.code()}
    for path in ("setup", "confirm", "backup-codes", "off"):
        assert token.post(f"{MINE}/{path}", json=body).status_code == 403


def test_google_accounts(client: TestClient, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    # One without a password: Google's own second step is the one that counts.
    client.post("/api/v1/projects", json={"name": "Platform"})
    enable_google(client)
    client.post("/api/v1/users/invite", json={"email": "alice@acme.io", "role": "viewer"})
    client.put(POLICY, json={"required": True})
    alice, _ = google_sign_in(client, monkeypatch, "alice@acme.io")
    assert alice.get(ME).json()["two_factor_setup"] is False
    assert alice.get(MINE).json()["available"] is False
    refused = alice.post(f"{MINE}/setup", json={"password": "x"})
    assert refused.status_code == 400 and "Google" in refused.json()["detail"]
    client.put(POLICY, json={"required": False})

    # One with a password that turned it on is asked here too: Google is no way around it.
    bob = Person(client, clock, "bob@acme.io")
    browser, callback = google_sign_in(client, monkeypatch, "bob@acme.io", "/map?a=1&b=2")
    assert callback.headers["location"] == "/login?step=code&next=%2Fmap%3Fa%3D1%26b%3D2"
    assert COOKIE not in browser.cookies and browser.get(ME).status_code == 401
    assert enter(browser, bob.code()) == 200


# Required by an admin


def test_only_admins_set_the_policy(client: TestClient, dev: Person) -> None:
    assert dev.browser.get(POLICY).status_code == 403
    assert dev.browser.put(POLICY, json={"required": True}).status_code == 403
    assert client.get(POLICY).json() == {"required": False}
    client.put(POLICY, json={"required": True})
    assert ("settings.two_factor", True, "required") in audit(client)
    body = {"password": dev.password, "code": dev.code()}
    assert dev.browser.post(f"{MINE}/off", json=body).status_code == 409


# Routes that take a secret of their own, not a session, and what they answer without it.
OWN_KEY = {
    "/api/v1/alerts/{source_id}": 401,  # the alert source's
    "/api/v1/agent/install.yaml": 401,  # the agent's install code
    "/api/v1/agent/register": 401,  # the agent's install code
    "/api/v1/agent/uninstall.yaml": 200,  # the same static text for everyone
    # Slack's and Teams' own signatures (ADR 0047)
    "/api/v1/chat/slack/commands": 401,
    "/api/v1/chat/slack/events": 401,
    "/api/v1/chat/slack/actions": 401,
    "/api/v1/chat/teams/messages": 401,
}


def test_required_users_can_do_nothing_until_they_set_it_up(
    client: TestClient, clock: Clock
) -> None:
    user_id = add_user(client, "dev")
    client.patch(f"/api/v1/users/{user_id}", json={"role": "admin"})
    before, _ = step_one(client, "dev")
    client.put(POLICY, json={"required": True})
    assert before.get("/api/v1/users").status_code == 200  # asked at the next sign-in

    browser, response = step_one(client, "dev")
    assert response.status_code == 200
    me = browser.get(ME).json()
    assert me == response.json()
    assert (me["two_factor_setup"], me["role"], me["projects"]) == (True, "user", [])

    # Every route is closed unless marked, so one added tomorrow is closed too.
    allowed = {ME, MINE, f"{MINE}/setup", f"{MINE}/confirm"}
    public = (LOGIN, "/api/v1/auth/logout", "/api/v1/auth/google", "/api/v1/auth/providers")
    # What an AI tool reads and sends before anybody is signed in (ADR 0054). Agreeing to it
    # (/oauth/authorize) and the MCP endpoint itself are closed like everything else.
    oauth = "/api/v1/oauth"
    public += (f"{oauth}/resource", f"{oauth}/.well-known", f"{oauth}/register")
    public += (f"{oauth}/token", f"{oauth}/revoke", "/.well-known/")
    # Ways to sign in: OpenID Connect, and what ee/ adds. Spelled out, so another route there is
    # checked like any other.
    sso = "/api/v1/auth/sso"
    allowed |= {f"{sso}/oidc/start", f"{sso}/oidc/callback", f"{sso}/ldap/login"}
    allowed |= {f"{sso}/saml/start", f"{sso}/saml/acs", f"{sso}/saml/finish"}
    checked = 0
    for path, methods in client.get("/openapi.json").json()["paths"].items():
        if path in allowed or path.startswith((*public, "/healthz", "/readyz", "/api/v1/connect")):
            continue
        for method in methods:
            url = path.replace("{", "").replace("}", "")
            answer = browser.request(method, url, **({} if method == "get" else {"json": {}}))
            if path in OWN_KEY:
                assert answer.status_code == OWN_KEY[path], path
                continue
            if path == "/api/v1/shared-report":  # takes a public link's token, no session
                assert answer.status_code == 422
                continue
            assert answer.status_code == 403, f"{method} {path}: {answer.status_code}"
            assert "two-factor" in answer.json()["detail"], f"{method} {path}"
            checked += 1
    assert checked > 80
    exec_url = "/api/v1/manager/exec?cluster_id=c&namespace=n&pod=p&container=c"
    with browser.websocket_connect(exec_url, headers={"origin": "http://testserver"}) as ws:
        assert ws.receive_json()["message"] == "Sign in to continue"

    dev = Person.__new__(Person)
    dev.client, dev.clock, dev.password, dev.browser = client, clock, "dev-password", browser
    dev.enroll()
    assert browser.get(ME).json()["role"] == "admin"
    assert browser.get("/api/v1/users").status_code == 200


def test_lifting_the_rule_frees_people_at_the_setup_screen(client: TestClient) -> None:
    add_user(client, "dev")
    client.put(POLICY, json={"required": True})
    browser, _ = step_one(client, "dev")
    assert browser.get("/api/v1/clusters?check=false").status_code == 403
    client.put(POLICY, json={"required": False})
    assert browser.get("/api/v1/clusters?check=false").status_code == 200


# Upgrading


def test_sessions_and_users_survive_the_upgrade(tmp_path: Path) -> None:
    url = database_url(tmp_path / "old.db")

    async def migrate(revision: str, then: Callable[[Any], Awaitable[Any]]) -> Any:
        engine = create_async_engine(url)

        def run(connection: Any) -> None:
            config = alembic_config(url)
            config.attributes["connection"] = connection
            step = command.upgrade if revision != "down" else command.downgrade
            step(config, revision if revision != "down" else "0017")

        try:
            async with engine.begin() as connection:
                await connection.run_sync(run)
                return await then(connection)
        finally:
            await engine.dispose()

    now = datetime.now(UTC)

    async def seed(connection: Any) -> None:
        await connection.execute(insert(User).values(id="u1", username="old"))
        columns = "token_hash, org_id, user_id, created_at, expires_at"
        await connection.execute(
            text(f"INSERT INTO auth_sessions ({columns}) VALUES ('h', 'default', 'u1', :a, :b)"),  # noqa: S608
            {"a": now, "b": now + timedelta(days=1)},
        )

    async def sessions(connection: Any) -> list[bool]:
        return list(await connection.scalars(select(AuthSession.setup_only)))

    async def nothing(_: Any) -> None: ...

    asyncio.run(migrate("0017", seed))
    assert asyncio.run(migrate("0022", sessions)) == [False]
    asyncio.run(migrate("down", nothing))
    assert asyncio.run(migrate("0022", sessions)) == [False]
