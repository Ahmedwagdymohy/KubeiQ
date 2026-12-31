"""Activity outside KubeiQ: export, retention and the live stream (ADR 0033)."""

import asyncio
import csv
import hashlib
import hmac
import io
import json
import ssl
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from tests.conftest import AUTH, MASTER_KEY
from tests.database import POSTGRES_URL
from tests.fake_registry import _certificate
from tests.test_auth import _anonymous, _sign_in

from conftest import Clock, Vendor
from kubeiq.auth import plan
from kubeiq.core import addresses, public_https
from kubeiq.core.extensions import Extensions
from kubeiq.db.models import AppSetting, AuditEvent
from kubeiq.db.session import get_sessionmaker
from kubeiq.main import create_app
from kubeiq.notifications.channels import SendError
from kubeiq_ee import audit
from kubeiq_ee.audit import events, export, retention, stream, webhook
from kubeiq_ee.licensing.api import build_router
from kubeiq_ee.licensing.manager import LicenseManager

ALL = ["audit-export", "audit-retention", "audit-stream"]
EXPORT = "/api/v1/audit/export"
SETTINGS = "/api/v1/settings/activity"
RETENTION, STREAM = f"{SETTINGS}/retention", f"{SETTINGS}/stream"
URL = "https://siem.example.test/collect?key=in-the-address"
SECRET = "a-signing-secret-of-ours"  # noqa: S105 - made up
ON = {"webhook": True, "log": False, "url": URL, "secret": SECRET}
T0 = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)


class Receiver:
    """Where the stream goes in most tests: keeps what arrives, or refuses it."""

    def __init__(self) -> None:
        self.got: list[dict[str, Any]] = []
        self.tried = 0
        self.error: str | None = None
        self.signed: set[tuple[str, str]] = set()
        self.logged: list[dict[str, Any]] = []
        self.after: Callable[[], None] | None = None

    def send(self, url: str, secret: str, body: bytes) -> None:
        self.tried += 1
        if self.error:
            raise SendError(self.error)
        self.signed.add((url, secret))
        self.got.append(json.loads(body))
        if self.after:
            self.after()

    def log(self, body: bytes) -> None:
        self.logged.append(json.loads(body))

    @property
    def targets(self) -> list[Any]:
        return [e.get("target") for e in self.got if e.get("action", "").startswith("k8s.")]


class KubeiQ:
    """The app with a license, restartable on the same data."""

    def __init__(self, vendor: Vendor, clock: Clock, receiver: Receiver) -> None:
        self.vendor, self.clock, self.receiver = vendor, clock, receiver
        self.running: TestClient | None = None

    def start(self) -> TestClient:
        self.stop()
        manager = LicenseManager(self.vendor.trusted, today=self.clock)
        extensions = Extensions(plan_source=manager, routers=[build_router(manager)])
        audit.register(extensions, stream.Stream(self.receiver.send, self.receiver.log))
        self.running = TestClient(create_app(extensions=extensions), headers=AUTH).__enter__()
        return self.running

    def stop(self) -> None:
        if self.running:
            self.running.__exit__(None, None, None)
            self.running = None

    def licensed(self, *features: str) -> TestClient:
        app = self.start()
        # Enterprise has all of them (auth/plans.py). Named ones: a Pro license with extras.
        key = self.vendor.license(plan="pro" if features else "enterprise", features=list(features))
        assert app.put("/api/v1/settings/license", json={"key": key}).status_code == 200
        return app


@pytest.fixture(autouse=True)
def _one_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    """``client`` is a second app on the same data. Its loops would take events the test waits for,
    and send them to the address for real."""
    register = audit.register

    def quiet(extensions: Extensions, own: stream.Stream | None = None) -> None:
        tasks = list(extensions.tasks)
        register(extensions, own)
        if own is None:
            extensions.tasks[:] = tasks

    monkeypatch.setattr(audit, "register", quiet)


@pytest.fixture
def receiver() -> Receiver:
    return Receiver()


@pytest.fixture
def kubeiq(
    client: TestClient,
    vendor: Vendor,
    clock: Clock,
    receiver: Receiver,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[KubeiQ]:
    monkeypatch.setattr(stream, "EVERY", 0.02)
    monkeypatch.setattr(stream, "FIRST_RETRY", 0.02)
    monkeypatch.setattr(stream, "LAST_RETRY", 0.05)
    monkeypatch.setattr(retention, "PAUSE", 0)
    public = [addresses.ipaddress.ip_address("93.184.215.14")]
    monkeypatch.setattr(addresses, "resolve", lambda url: public)
    app = KubeiQ(vendor, clock, receiver)
    yield app
    app.stop()
    plan.use(None)


def call(app: TestClient, fn: Callable[..., Any], *args: Any) -> Any:
    """Run a coroutine function on the app's own event loop."""
    assert app.portal
    return app.portal.call(fn, *args)


def event(target: str = "deployments/web", **change: Any) -> dict[str, Any]:
    return {"username": "dev", "action": "k8s.scale", "target": target, "created_at": T0} | change


def add(app: TestClient, *rows: dict[str, Any]) -> list[int]:
    async def write() -> list[int]:
        async with get_sessionmaker()() as session:
            made = [AuditEvent(**row) for row in rows]
            for one in made:  # one by one, so their numbers follow the order given
                session.add(one)
                await session.flush()
            await session.commit()
            return [one.id for one in made]

    return list(call(app, write))


def targets(app: TestClient) -> set[str | None]:
    async def read() -> set[str | None]:
        async with get_sessionmaker()() as session:
            return set(await session.scalars(select(AuditEvent.target)))

    return set(call(app, read))


def stored(app: TestClient) -> str:
    async def read() -> str:
        async with get_sessionmaker()() as session:
            return json.dumps(list(await session.scalars(select(AppSetting.value))))

    return str(call(app, read))


def until(done: Callable[[], Any], what: str = "it", seconds: float = 10) -> None:
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, f"{what} did not happen"
        time.sleep(0.01)


def activity(app: TestClient, action: str) -> list[Any]:
    return [e for e in app.get("/api/v1/audit?limit=500").json() if e["action"] == action]


def rows(app: TestClient, **params: Any) -> list[dict[str, str]]:
    response = app.get(EXPORT, params=params)
    assert response.status_code == 200, response.text
    return list(csv.DictReader(io.StringIO(response.text)))


def objects(app: TestClient, **params: Any) -> list[dict[str, Any]]:
    response = app.get(EXPORT, params={"format": "jsonl", **params})
    assert response.status_code == 200, response.text
    return [json.loads(line) for line in response.text.splitlines()]


def ago(**delta: float) -> datetime:
    return datetime.now(UTC) - timedelta(**delta)


# Who may, and with which license

EVERYTHING = [
    ("GET", EXPORT, None),
    ("GET", SETTINGS, None),
    ("PUT", RETENTION, {"days": 30}),
    ("PUT", STREAM, ON),
    ("DELETE", f"{STREAM}/webhook", None),
    ("POST", f"{STREAM}/test", None),
]


def ask(who: TestClient, **headers: Any) -> set[int]:
    return {who.request(m, url, json=body, **headers).status_code for m, url, body in EVERYTHING}


def test_admins_only_and_never_an_api_token(kubeiq: KubeiQ) -> None:
    app = kubeiq.licensed()
    people = {}
    for name in ("vera", "eddy"):
        body = {"username": name, "password": "dev-password"}
        people[name] = app.post("/api/v1/users", json=body).json()["id"]
    members = [
        {"user_id": people["vera"], "role": "viewer"},
        {"user_id": people["eddy"], "role": "editor"},
    ]
    scopes = [{"cluster_id": "a", "namespaces": []}]
    body = {"name": "One", "scopes": scopes, "members": members}
    assert app.post("/api/v1/projects", json=body).status_code == 201
    add(app, event())

    assert ask(_anonymous(app)) == {401}
    for name in people:
        assert ask(_sign_in(app, name, "dev-password")) == {403}

    admin = _sign_in(app, "admin", MASTER_KEY)
    token = admin.post("/api/v1/me/tokens", json={"name": "siem"}).json()["token"]
    assert ask(_anonymous(app), headers={"Authorization": f"Bearer {token}"}) == {403}
    assert not activity(app, "settings.activity.export")
    assert not activity(app, "settings.activity.stream")


def test_without_a_license_nothing_changes(kubeiq: KubeiQ) -> None:
    app = kubeiq.start()
    add(app, event("deployments/ancient", created_at=ago(days=4000)))
    for method, url, body in (EVERYTHING[0], EVERYTHING[2], EVERYTHING[3], EVERYTHING[5]):
        refused = app.request(method, url, json=body)
        assert refused.status_code == 402
        assert "is part of the Enterprise plan" in refused.json()["detail"]
    seen = app.get(SETTINGS).json()
    assert seen["can_export"] is False
    assert seen["retention"] == {"licensed": False, "days": None}
    assert seen["stream"]["webhook"]["state"] == "off"
    assert call(app, retention.clean) == 0
    assert "deployments/ancient" in targets(app)
    assert kubeiq.receiver.tried == 0
    assert app.get("/api/v1/audit/search").json()["total"] >= 1  # the log itself is free


def test_each_feature_is_licensed_alone(kubeiq: KubeiQ) -> None:
    app = kubeiq.licensed("audit-export")
    assert app.get(EXPORT).status_code == 200
    assert app.put(RETENTION, json={"days": 30}).status_code == 402
    assert app.put(STREAM, json=ON).status_code == 402


def test_an_ended_license_pauses_everything_and_deletes_nothing(
    kubeiq: KubeiQ, clock: Clock, receiver: Receiver
) -> None:
    app = kubeiq.licensed()
    assert app.put(RETENTION, json={"days": 30}).status_code == 200
    assert app.put(STREAM, json=ON).status_code == 200
    until(lambda: receiver.got, "the stream")

    clock.today += timedelta(days=365)
    time.sleep(0.1)  # a delivery under way may end
    before = len(receiver.got)
    add(app, event("deployments/old", created_at=ago(days=90)), event("deployments/late"))
    assert call(app, retention.clean) == 0
    time.sleep(0.2)
    assert len(receiver.got) == before
    assert "deployments/old" in targets(app)
    seen = app.get(SETTINGS).json()
    assert seen["stream"]["webhook"]["state"] == "paused"
    assert seen["stream"]["webhook"]["behind"] == 2
    assert seen["retention"] == {"licensed": False, "days": 30}
    refused = app.get(EXPORT)
    assert refused.status_code == 402 and "license ended on" in refused.json()["detail"]

    # A renewed license: the stream continues where it stopped, and only then retention deletes.
    clock.today -= timedelta(days=365)
    until(lambda: "deployments/late" in receiver.targets, "the rest")
    assert receiver.targets == ["deployments/old", "deployments/late"]
    until(lambda: app.get(SETTINGS).json()["stream"]["webhook"]["behind"] == 0, "caught up")
    call(app, retention.clean)
    assert "deployments/old" not in targets(app)


def test_the_receiver_can_be_removed_after_the_license_ended(kubeiq: KubeiQ, clock: Clock) -> None:
    app = kubeiq.licensed()
    app.put(STREAM, json=ON)
    clock.today += timedelta(days=365)
    left = app.delete(f"{STREAM}/webhook")
    assert left.status_code == 200
    assert left.json()["stream"]["host"] is None and left.json()["stream"]["secret_set"] is False
    assert app.delete(f"{STREAM}/webhook").status_code == 404


# Export


def test_export_has_the_order_filters_and_range_of_the_page(
    kubeiq: KubeiQ, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(export, "BATCH", 2)  # the seams between batches are in the test
    app = kubeiq.licensed()
    ids = add(
        app,
        event("deployments/a", created_at=T0),
        event("deployments/b", created_at=T0),  # the same moment, three times over a seam
        event("deployments/c", created_at=T0),
        event("pods/d", created_at=T0 + timedelta(hours=1), username="ops", cluster_id="prod"),
        event("deployments/e", created_at=T0 - timedelta(days=9), action="k8s.restart"),
    )
    day = {"since": "2027-03-01T00:00:00Z", "until": "2027-03-02T00:00:00Z"}
    wanted = [ids[3], ids[2], ids[1], ids[0]]
    assert [int(r["id"]) for r in rows(app, **day)] == wanted
    assert [o["id"] for o in objects(app, **day)] == wanted

    filters: list[dict[str, str]] = [
        {"action": "k8s."},
        {"action": "k8s.restart"},
        {"username": "ops"},
        {"cluster_id": "prod"},
        {"q": "DEPLOYMENTS/B"},
    ]
    for params in filters:
        page = app.get("/api/v1/audit/search", params=params).json()
        assert page["total"], params
        assert [o["id"] for o in objects(app, **params)] == [e["id"] for e in page["items"]]

    # The start is in, the end is out, and a time without a zone is UTC.
    edge = "2027-03-01T13:00:00"
    assert [o["target"] for o in objects(app, since=edge)][-1] == "pods/d"
    assert "pods/d" not in [o["target"] for o in objects(app, until=edge)]
    backwards = app.get(EXPORT, params={"since": day["until"], "until": day["since"]})
    assert backwards.status_code == 422
    assert app.get(EXPORT, params={"format": "xlsx"}).status_code == 422


def test_an_export_is_recorded_and_is_a_download(kubeiq: KubeiQ) -> None:
    app = kubeiq.licensed()
    add(app, event(), event())
    answer = app.get(EXPORT, params={"username": "dev", "since": "2027-01-01T00:00:00Z"})
    assert answer.headers["content-type"].startswith("text/csv")
    assert answer.headers["content-disposition"].startswith('attachment; filename="kubeiq-act')
    assert "settings.activity.export" not in answer.text
    [made] = activity(app, "settings.activity.export")
    assert made["username"] == "admin"
    assert made["detail"] == "2 events as CSV, since 2027-01-01 00:00 UTC, user dev"


@pytest.mark.parametrize("start", ["=", "+", "-", "@", "\t=", "\r=", "\n=", "  =", "\uff1d"])
def test_a_cell_never_runs_as_a_formula(kubeiq: KubeiQ, start: str) -> None:
    app = kubeiq.licensed()
    bad = f'{start}HYPERLINK("https://evil.test","x"),1'
    add(app, event(bad, username=f"{start}cmd", detail=bad, namespace=bad, cluster_id=bad))
    [row] = rows(app, action="k8s.scale")
    for column in ("user", "target", "detail", "namespace", "cluster_id"):
        assert row[column].startswith("'"), column
    assert row["target"] == f"'{bad}"
    [same] = objects(app, action="k8s.scale")
    assert same["target"] == bad  # JSON is for machines and stays exact


def test_no_secret_leaves(kubeiq: KubeiQ, receiver: Receiver) -> None:
    app = kubeiq.licensed()
    app.put(STREAM, json=ON)
    token = "ghp_" + "a1B2c3D4e5" * 4
    add(
        app,
        event("pods/auth-proxy:/etc/hosts", action="k8s.download"),
        event(detail=f"Forbidden: token={token}"),
        event("secrets/db", action="k8s.edit", ok=False, detail='Invalid value: "hunter2"'),
        event(None, username="hunter2", action="auth.login", ok=False),
        event(None, username="saml", action="auth.login", ok=False),
        event(None, username="admin", action="auth.login", ok=False),
    )
    until(lambda: len([e for e in receiver.got if e["user"] == "admin" and not e["ok"]]) == 1)
    app.get(EXPORT)
    exported = objects(app)
    sent = [e for e in receiver.got if e["time"].startswith("2027-03-01")]
    users = ["dev", "dev", "dev", "(unknown user)", "saml", "admin"]
    assert [e["user"] for e in sent] == users
    assert sent[0]["target"] == "pods/auth-proxy:/etc/hosts"  # not mistaken for a secret
    assert [e | {"type": "kubeiq.audit"} for e in exported if e["id"] in {s["id"] for s in sent}][
        ::-1
    ] == sent
    for text_ in (json.dumps(receiver.got), json.dumps(exported), json.dumps(rows(app))):
        for secret in (token, "hunter2", SECRET, "in-the-address"):
            assert secret not in text_


# The live stream


def test_the_address_and_secret_are_write_only(kubeiq: KubeiQ, receiver: Receiver) -> None:
    app = kubeiq.licensed()
    missing = app.put(STREAM, json={"webhook": True, "log": False, "url": URL})
    assert missing.status_code == 422
    answer = app.put(STREAM, json=ON)
    seen = answer.json()["stream"]
    assert seen["host"] == "siem.example.test" and seen["secret_set"] is True
    everything = answer.text + app.get(SETTINGS).text + stored(app) + app.get("/api/v1/audit").text
    assert SECRET not in everything and "in-the-address" not in everything
    assert activity(app, "settings.activity.stream")[0]["detail"] == "to siem.example.test"

    # Leaving them out keeps them.
    assert app.put(STREAM, json={"webhook": True, "log": False}).status_code == 200
    until(lambda: receiver.got)
    assert receiver.signed == {(URL, SECRET)}


@pytest.mark.parametrize(
    ("url", "leads_to", "why"),
    [
        ("http://siem.example.test/", "93.184.215.14", "must start with https://"),
        ("https://user:pw@siem.example.test/", "93.184.215.14", "user name and password"),
        ("https://siem.example.test:99999/", "93.184.215.14", "not a valid address"),
        ("https://siem.example.test/", "169.254.169.254", "internal address"),
        ("https://siem.example.test/", "100.100.100.200", "internal address"),
        ("https://siem.example.test/", "127.0.0.1", "internal address"),
        ("https://siem.example.test/", "10.0.0.7", "KUBEIQ_ALLOW_PRIVATE_WEBHOOKS"),
    ],
)
def test_addresses_it_never_calls(
    kubeiq: KubeiQ, monkeypatch: pytest.MonkeyPatch, url: str, leads_to: str, why: str
) -> None:
    app = kubeiq.licensed()
    found = [addresses.ipaddress.ip_address(leads_to)]
    monkeypatch.setattr(addresses, "resolve", lambda _: found)
    refused = app.put(STREAM, json=ON | {"url": url})
    assert refused.status_code == 422 and why in refused.json()["detail"]
    assert app.get(SETTINGS).json()["stream"]["host"] is None


def test_every_event_arrives_in_order_through_an_outage(kubeiq: KubeiQ, receiver: Receiver) -> None:
    app = kubeiq.licensed()
    add(app, event("deployments/before"))
    app.put(STREAM, json=ON)
    until(lambda: receiver.got)
    assert receiver.got[0]["action"] == "settings.activity.stream"  # starts with being turned on

    receiver.error = "The receiver answered 503"
    ids = add(app, event("deployments/a"), event("deployments/b"), event("deployments/c"))
    until(lambda: receiver.tried > 4, "trying again")
    failing = app.get(SETTINGS).json()["stream"]["webhook"]
    assert (failing["state"], failing["behind"]) == ("failing", 3)
    assert failing["error"] == "The receiver answered 503"
    assert failing["failing_since"] and failing["last_delivered"]
    assert app.get("/api/v1/audit").status_code == 200  # the app does not notice

    receiver.error = None
    until(lambda: len(receiver.targets) == 3, "recovery")
    assert [e["id"] for e in receiver.got[1:]] == ids  # the same moment, each of them, once
    until(lambda: app.get(SETTINGS).json()["stream"]["webhook"]["state"] == "delivering")
    healthy = app.get(SETTINGS).json()["stream"]["webhook"]
    assert (healthy["behind"], healthy["error"], healthy["failing_since"]) == (0, None, None)


def test_a_restart_in_the_middle_continues(kubeiq: KubeiQ, receiver: Receiver) -> None:
    app = kubeiq.licensed()
    app.put(STREAM, json=ON)
    until(lambda: receiver.got)

    def down_after_two() -> None:
        if len(receiver.targets) == 2:
            receiver.error = "The receiver answered 500"

    receiver.after = down_after_two
    names = [f"deployments/{n}" for n in range(6)]
    add(app, *(event(n) for n in names))
    until(lambda: receiver.error, "the outage")
    kubeiq.stop()

    receiver.error = receiver.after = None
    app = kubeiq.start()
    until(lambda: len(receiver.targets) == 6, "the rest after the restart")
    assert receiver.targets == names


def test_stopping_finishes_the_delivery_under_way(kubeiq: KubeiQ, receiver: Receiver) -> None:
    app = kubeiq.licensed()
    app.put(STREAM, json=ON)
    until(lambda: receiver.got)
    receiver.after = lambda: time.sleep(0.3)  # the receiver has it, and is slow to say so
    add(app, event("deployments/a"), event("deployments/b"))
    until(lambda: receiver.targets == ["deployments/a"])
    began = time.monotonic()
    kubeiq.stop()
    assert time.monotonic() - began < 5
    assert receiver.targets == ["deployments/a"]  # and does not start the next one
    receiver.after = None
    kubeiq.start()
    until(lambda: "deployments/b" in receiver.targets)
    assert receiver.targets == ["deployments/a", "deployments/b"]


def test_a_crash_before_the_place_is_stored_sends_twice_and_never_skips(
    kubeiq: KubeiQ, receiver: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = kubeiq.licensed()
    app.put(STREAM, json=ON)
    until(lambda: receiver.got and not app.get(SETTINGS).json()["stream"]["webhook"]["behind"])
    real, broken, failed = stream._store, [True], []

    async def store(*args: Any) -> None:
        if broken:
            failed.append(args)
            raise OSError("database went away")
        await real(*args)

    monkeypatch.setattr(stream, "_store", store)
    ids = add(app, event("deployments/a"), event("deployments/b"))
    until(lambda: failed, "the first delivery")
    broken.clear()
    kubeiq.start()
    until(lambda: "deployments/b" in receiver.targets)
    assert receiver.targets == ["deployments/a", "deployments/a", "deployments/b"]
    assert [e["id"] for e in receiver.got if e["id"] in ids] == [ids[0], *ids]


def test_clearing_activity_never_hides_later_events(kubeiq: KubeiQ, receiver: Receiver) -> None:
    """SQLite would give the first event after clearing number 1, long before the cursor."""
    app = kubeiq.licensed()
    app.put(STREAM, json=ON)
    add(app, *(event(f"deployments/{n}") for n in range(20)))
    until(lambda: len(receiver.targets) == 20)
    body = {"confirm": "clear activity"}
    assert app.post("/api/v1/settings/danger/clear-activity", json=body).status_code == 204
    until(lambda: receiver.got[-1]["action"] == "settings.activity.clear", "the clearing itself")


def test_off_and_on_again_leaves_no_gap(kubeiq: KubeiQ, receiver: Receiver) -> None:
    app = kubeiq.licensed()
    app.put(STREAM, json=ON)
    until(lambda: receiver.got)
    off = app.put(STREAM, json={"webhook": False, "log": False}).json()["stream"]["webhook"]
    assert off["state"] == "off"
    time.sleep(0.1)
    before = len(receiver.got)
    add(app, event("deployments/meanwhile"))
    time.sleep(0.1)
    assert len(receiver.got) == before
    app.put(STREAM, json={"webhook": True, "log": False})
    until(lambda: receiver.targets == ["deployments/meanwhile"])


def test_a_reset_takes_the_stream_with_it(kubeiq: KubeiQ, receiver: Receiver) -> None:
    app = kubeiq.licensed()
    app.put(STREAM, json=ON)
    until(lambda: receiver.got)
    body = {"confirm": "reset workspace"}
    assert app.post("/api/v1/settings/danger/reset", json=body).status_code == 204
    time.sleep(0.1)
    assert stream.KEY not in stored(app)
    assert app.get(SETTINGS).json()["stream"]["host"] is None


def test_the_log_and_the_receiver_do_not_wait_for_each_other(
    kubeiq: KubeiQ, receiver: Receiver
) -> None:
    app = kubeiq.licensed()
    receiver.error = "The receiver answered 500"
    app.put(STREAM, json=ON | {"log": True})
    add(app, event("deployments/a"))
    until(lambda: receiver.logged and receiver.logged[-1]["target"] == "deployments/a")
    seen = app.get(SETTINGS).json()["stream"]
    assert seen["webhook"]["state"] == "failing"
    assert (seen["log"]["state"], seen["log"]["error"]) == ("delivering", None)


def test_the_log_is_one_line_of_json_per_event(capsys: pytest.CaptureFixture[str]) -> None:
    body = stream.encode({"target": "a\nb\u2028c\x1b[31m\x9b"})
    stream.write_log(body)
    out = capsys.readouterr().out
    assert out.count("\n") == 1 and out.isascii() and "\x1b" not in out
    assert json.loads(out)["target"] == "a\nb\u2028c\x1b[31m\x9b"


def test_send_test(kubeiq: KubeiQ, receiver: Receiver) -> None:
    app = kubeiq.licensed()
    assert app.post(f"{STREAM}/test").status_code == 422  # nothing saved yet
    app.put(STREAM, json=ON | {"webhook": False})
    assert app.post(f"{STREAM}/test").json() == {"ok": True, "error": None}
    [got] = receiver.got
    assert got["type"] == "kubeiq.audit.test" and "id" not in got
    receiver.error = "The receiver answered 401"
    answer = app.post(f"{STREAM}/test").json()
    assert answer == {"ok": False, "error": "The receiver answered 401"}


def test_waits_grow_and_stay_bounded(kubeiq: KubeiQ, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream, "FIRST_RETRY", 5.0)
    monkeypatch.setattr(stream, "LAST_RETRY", 300.0)
    kubeiq.licensed()
    one = stream.Stream(lambda *_: None)

    async def waits() -> list[float]:
        return [
            await one._failed("webhook", stream.Place(cursor=0, error="x"), "x") for _ in range(9)
        ]

    assert kubeiq.running
    assert call(kubeiq.running, waits) == [5, 10, 20, 40, 80, 160, 300, 300, 300]


@pytest.mark.skipif(not POSTGRES_URL, reason="SQLite has one writer at a time")
def test_an_event_that_commits_late_is_not_skipped(kubeiq: KubeiQ, receiver: Receiver) -> None:
    """Postgres numbers rows when they are written: 7 can commit after 8."""
    app = kubeiq.licensed()
    app.put(STREAM, json=ON)
    until(lambda: receiver.got)

    async def race() -> tuple[int, list[Any]]:
        async with get_sessionmaker()() as slow:
            late = AuditEvent(**event("deployments/late"))
            slow.add(late)
            await slow.flush()
            async with get_sessionmaker()() as fast:
                early = AuditEvent(**event("deployments/early"))
                fast.add(early)
                await fast.commit()
            assert early.id > late.id
            await asyncio.sleep(0.5)
            waiting = list(receiver.targets)
            await slow.commit()
            return late.id, waiting

    _, waiting = call(app, race)
    assert waiting == []
    until(lambda: len(receiver.targets) == 2)
    assert receiver.targets == ["deployments/late", "deployments/early"]


@pytest.mark.skipif(not POSTGRES_URL, reason="SQLite has one writer at a time")
def test_a_stuck_writer_delays_but_does_not_block(kubeiq: KubeiQ) -> None:
    app = kubeiq.licensed()

    async def stuck() -> tuple[int | None, bool]:
        async with get_sessionmaker()() as slow:
            slow.add(AuditEvent(**event()))
            await slow.flush()
            during = await events.settled_id(wait=0.2)
            await slow.rollback()
        return during, await events.settled_id(wait=0.2) is not None

    assert call(app, stuck) == (None, True)


# Retention


def test_retention_deletes_exactly_what_is_older(
    kubeiq: KubeiQ, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(retention, "BATCH", 2)
    app = kubeiq.licensed()
    now = datetime.now(UTC)
    limit = now - timedelta(days=30)
    old = [event(f"pods/{n}", created_at=limit - timedelta(days=n)) for n in range(1, 6)]
    add(
        app,
        *old,
        event("pods/just-over", created_at=limit - timedelta(microseconds=1)),
        event("pods/exact", created_at=limit),
        event("pods/new", created_at=now),
    )
    assert call(app, retention.clean, now) == 0  # for ever is the default

    async def set_days() -> None:
        async with get_sessionmaker()() as session:
            await retention.repository.put_value(session, retention.KEY, {"days": 30})

    call(app, set_days)
    assert call(app, retention.clean, now) == 6
    left = {t for t in targets(app) if t and t.startswith("pods/")}
    assert left == {"pods/exact", "pods/new"}


def test_changing_retention_is_recorded_and_starts_at_once(kubeiq: KubeiQ) -> None:
    app = kubeiq.licensed()
    add(app, event("pods/old", created_at=ago(days=40)))
    assert app.put(RETENTION, json={"days": 30}).json()["retention"]["days"] == 30
    until(lambda: "pods/old" not in targets(app), "the deletion")
    app.put(RETENTION, json={"days": 30})  # nothing changed, nothing recorded
    app.put(RETENTION, json={"days": None})
    details = [e["detail"] for e in activity(app, "settings.activity.retention")]
    assert details == ["30 days to for ever", "for ever to 30 days"]
    for days in (0, 6, -1, 3651):
        assert app.put(RETENTION, json={"days": days}).status_code == 422


def test_the_last_sign_in_of_a_user_stays(kubeiq: KubeiQ) -> None:
    app = kubeiq.licensed()
    app.post("/api/v1/users", json={"username": "vera", "password": "dev-password"})
    sign_in = {"action": "auth.login", "target": None}
    add(
        app,
        event(**sign_in, username="vera", created_at=ago(days=90)),
        event(**sign_in, username="vera", created_at=ago(days=80)),
        event(**sign_in, username="gone", created_at=ago(days=80)),
    )
    app.put(RETENTION, json={"days": 30})
    until(lambda: len(activity(app, "auth.login")) == 1, "the deletion")
    [vera] = [u for u in app.get("/api/v1/users").json()["users"] if u["username"] == "vera"]
    assert vera["status"] == "active" and vera["last_sign_in"]


def test_retention_waits_for_the_stream(kubeiq: KubeiQ, receiver: Receiver) -> None:
    app = kubeiq.licensed()
    app.put(STREAM, json=ON)
    until(lambda: receiver.got)
    receiver.error = "The receiver answered 503"
    add(app, event("pods/unsent", created_at=ago(days=40)))
    app.put(RETENTION, json={"days": 30})
    assert call(app, retention.clean) == 0
    receiver.error = None
    until(lambda: app.get(SETTINGS).json()["stream"]["webhook"]["behind"] == 0)
    call(app, retention.clean)
    assert receiver.targets == ["pods/unsent"]
    assert "pods/unsent" not in targets(app)

    # Turning the stream off gives up on the rest.
    receiver.error = "The receiver answered 503"
    add(app, event("pods/given-up", created_at=ago(days=40)))
    app.put(STREAM, json={"webhook": False, "log": False})
    until(lambda: "pods/given-up" not in targets(app), "the deletion")


def test_a_failing_background_task_does_not_end(
    kubeiq: KubeiQ, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    async def broken(**_: Any) -> int:
        calls.append(1)
        raise RuntimeError("no database")

    monkeypatch.setattr(retention, "clean", broken)
    app = kubeiq.licensed()
    until(lambda: calls)
    app.put(RETENTION, json={"days": 30})
    until(lambda: len(calls) > 1, "the next try")
    assert app.get("/api/v1/audit").status_code == 200


# The real sender, over TLS on this machine


class Collector:
    """An HTTPS receiver that stands in for siem's address."""

    def __init__(self, folder: Path) -> None:
        self.status, self.location, self.slow = 200, "", False
        self.asked: list[tuple[str, dict[str, str], bytes]] = []
        self.connected: list[tuple[str, int]] = []
        self.pem = _certificate(folder)
        collector = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                collector.asked.append((self.path, dict(self.headers), body))
                try:
                    if collector.slow:  # a header now and then: no socket timeout ends this
                        self.wfile.write(b"HTTP/1.1 200 OK\r\n")
                        for n in range(100):
                            self.wfile.write(f"X-{n}: y\r\n".encode())
                            time.sleep(0.05)
                    self.send_response(collector.status)
                    if collector.location:
                        self.send_header("Location", collector.location)
                    self.end_headers()
                    self.wfile.write(b"x" * 5_000_000)  # never read
                except OSError:
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.pem)
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()


SIEM = "https://registry.example.test:8443/in?a=b"  # a name the test certificate has


@pytest.fixture
def collector(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Collector]:
    one = Collector(tmp_path)
    connect, context = public_https._connect, ssl.create_default_context
    public = [addresses.ipaddress.ip_address("93.184.215.14")]

    def local(address: str, port: int, timeout: float) -> Any:
        one.connected.append((address, port))
        return connect("127.0.0.1", one.server.server_address[1], timeout)

    monkeypatch.setattr(addresses, "resolve", lambda url: public)
    monkeypatch.setattr(public_https, "_connect", local)
    monkeypatch.setattr(
        public_https.ssl, "create_default_context", lambda: context(cafile=str(one.pem))
    )
    yield one
    one.server.shutdown()
    one.server.server_close()


def test_the_sender_signs_and_goes_to_the_checked_address(collector: Collector) -> None:
    webhook.send(SIEM, SECRET, b'{"id":1}')
    [(path, headers, body)] = collector.asked
    assert (path, body) == ("/in?a=b", b'{"id":1}')
    assert headers["Host"] == "registry.example.test:8443"
    signature = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    assert headers["X-KubeiQ-Signature"] == f"sha256={signature}"
    assert collector.connected == [("93.184.215.14", 8443)]


def test_the_sender_follows_no_redirect(collector: Collector) -> None:
    collector.status, collector.location = 307, "https://169.254.169.254/"
    with pytest.raises(SendError, match="redirects elsewhere"):
        webhook.send(SIEM, SECRET, b"{}")
    assert len(collector.asked) == 1


def test_the_sender_says_what_is_wrong(
    collector: Collector, monkeypatch: pytest.MonkeyPatch
) -> None:
    collector.status = 403
    with pytest.raises(SendError, match="The receiver answered 403"):
        webhook.send(SIEM, SECRET, b"{}")

    monkeypatch.setattr(webhook, "TIMEOUT", 0.3)
    collector.slow = True
    began = time.monotonic()
    with pytest.raises(SendError, match="took longer than"):
        webhook.send(SIEM, SECRET, b"{}")
    assert time.monotonic() - began < 2

    with pytest.raises(SendError, match="certificate is not trusted"):
        webhook.send("https://other.example.test/", SECRET, b"{}")

    def refuse(*_: Any) -> Any:
        raise ConnectionRefusedError

    monkeypatch.setattr(public_https, "_connect", refuse)
    with pytest.raises(SendError, match="Could not connect to the receiver"):
        webhook.send(SIEM, SECRET, b"{}")


# The migration


@pytest.mark.skipif(bool(POSTGRES_URL), reason="Postgres never reuses a number")
def test_old_events_survive_the_rebuild_of_the_table(tmp_path: Path) -> None:
    from tests.test_ai_connections import _migrate, _sql

    url = f"sqlite+aiosqlite:///{tmp_path}/old.db"
    _migrate(url, "0027")
    insert = (
        "INSERT INTO audit_events (org_id, created_at, username, action, ok) "
        "VALUES ('default', '2027-01-01 00:00:00.000000', 'admin', 'auth.login', 1)"
    )
    for _ in range(3):
        _sql(url, insert)
    _migrate(url, "0030")
    assert _sql(url, "SELECT count(*), max(id) FROM audit_events") == [(3, 3)]
    _sql(url, "DELETE FROM audit_events")
    _sql(url, insert)
    assert _sql(url, "SELECT id FROM audit_events") == [(4,)]
    names = _sql(url, "SELECT name FROM sqlite_master WHERE tbl_name = 'audit_events'")
    assert ("ix_audit_org_created",) in names
    _migrate(url, "0027", down=True)
    assert _sql(url, "SELECT id FROM audit_events") == [(4,)]


def test_the_lock_query_runs(kubeiq: KubeiQ) -> None:
    app = kubeiq.licensed()

    async def ask_() -> tuple[int | None, int]:
        async with get_sessionmaker()() as session:
            newest = await session.scalar(text("SELECT max(id) FROM audit_events"))
        return await events.settled_id(), newest

    settled, newest = call(app, ask_)
    assert settled == newest
