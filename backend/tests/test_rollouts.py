"""Deployment verification (ADR 0052): a rollout is judged healthy, regressed or inconclusive from
what Watch's scans find, told to the channels and to the pull request it came from."""

import asyncio
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from kubeiq.changes.models import Change
from kubeiq.collectors.models import Gap
from kubeiq.db.models import (
    AlertOutbox,
    AuditEvent,
    AutofixRun,
    ChangeEntry,
    CostChange,
    RolloutCheck,
)
from kubeiq.db.session import get_sessionmaker
from kubeiq.fixes.verify import Rollout
from kubeiq.gitops.models import App, Delivery, Resource, Source, State
from kubeiq.notifications import outbox
from kubeiq.notifications.models import Alert
from kubeiq.rollouts import service
from kubeiq.watch import service as watch
from tests.fake_git import TOKEN, FakeGit
from tests.test_api_tokens import member, sign_in
from tests.test_watch import CLUSTER, NOW, diagnosis, project, report

PUT = outbox.put
WEB = "Deployment/shop/web"
DONE = Rollout(done=True)
SHA = "b54893d44d88a01f3a9612b2bea0a1748a715369"


def at(minutes: float) -> datetime:
    return NOW + timedelta(minutes=minutes)


def rolled_out(
    ref: str = WEB, minutes: float = 0, manager: str = "kubectl-client-side-apply"
) -> None:
    change = Change(
        kind="rollout",
        ref=ref,
        namespace=ref.split("/")[1],
        at=at(minutes),
        title="The image went from 1.4.2 to 1.5.0",
    )

    async def add() -> None:
        async with get_sessionmaker()() as session:
            session.add(
                ChangeEntry(
                    cluster_id=CLUSTER,
                    namespace=change.namespace,
                    ref=ref,
                    at=change.at,
                    data={
                        "change": change.model_dump(mode="json"),
                        "manager": manager,
                        "before": None,
                    },
                )
            )
            await session.commit()

    asyncio.run(add())


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The cluster as the checks see it: each workload's rollout status, the GitOps apps, and
    the alerts that went out."""
    seen: dict[str, Any] = {"status": {}, "apps": [], "alerts": []}

    def status(api: Any, target: Any) -> Rollout | None:
        found: Rollout | None = seen["status"].get(target.name, DONE)
        return found

    async def state_of(cluster_id: str, api: Any, fresh: bool = False, **_: Any) -> State:
        return State(tools=["argocd"], apps=seen["apps"])

    async def put(session: Any, alert: Alert, now: datetime | None = None) -> bool:
        seen["alerts"].append(alert)
        return True

    service._waiting.clear()
    monkeypatch.setattr(service, "_status", status)
    monkeypatch.setattr(service.gitops, "state_of", state_of)
    monkeypatch.setattr(service.outbox, "put", put)
    return seen


def scan(minutes: float, *diagnoses: Any, gaps: list[Gap] | None = None) -> None:
    found = report(*diagnoses, gaps=gaps)

    async def run() -> None:
        async with get_sessionmaker()() as session:
            await watch.sync(session, found, at(minutes))
        await service.after_scan(None, found, "staging", at(minutes))  # type: ignore[arg-type]

    asyncio.run(run())


def checks() -> list[RolloutCheck]:
    async def rows() -> list[RolloutCheck]:
        async with get_sessionmaker()() as session:
            found = await session.scalars(select(RolloutCheck).order_by(RolloutCheck.at))
            return list(found.all())

    return asyncio.run(rows())


def verdicts() -> list[tuple[str, str | None]]:
    return [(c.verdict, c.detail) for c in checks()]


def test_a_rollout_that_stays_quiet_is_healthy_after_ten_minutes(
    client: TestClient, world: dict[str, Any]
) -> None:
    rolled_out(minutes=-1)
    scan(0)
    assert verdicts() == [("watching", None)]
    scan(5)
    assert verdicts() == [("watching", None)] and not world["alerts"]
    scan(10)
    assert verdicts() == [
        ("healthy", "Every pod runs the new version and nothing failed for 10 minutes")
    ]
    alert = world["alerts"][0]
    assert alert.rule == "rollout.healthy" and "Deployment web in shop" in alert.title
    assert "The image went from 1.4.2 to 1.5.0, with kubectl" in alert.text
    scan(15)  # decided once
    assert len(checks()) == 1 and len(world["alerts"]) == 1


def test_a_new_problem_after_the_rollout_is_a_regression(
    client: TestClient, world: dict[str, Any]
) -> None:
    rolled_out(minutes=-1)
    crash = diagnosis(WEB)
    scan(0, crash)  # one minute in: it may be the rollout itself
    assert verdicts() == [("watching", None)]
    scan(5, crash)
    verdict, detail = verdicts()[0]
    assert verdict == "regressed"
    assert detail == "CrashLoopBackOff: Environment variable DATABASE_URL is missing"
    alert = world["alerts"][0]
    assert alert.rule == "rollout.regressed" and alert.title.startswith("Rollout made it worse")


def fixing(status: str) -> None:
    """The one automatic fix of ``WEB`` is now at ``status``."""

    async def put() -> None:
        async with get_sessionmaker()() as session:
            run = await session.scalar(select(AutofixRun)) or AutofixRun(
                project_id="p",
                cluster_id=CLUSTER,
                namespace="shop",
                workload=WEB,
                kind="memory",
                problem="OOMKilled",
                mode="auto",
            )
            run.status = status
            session.add(run)
            await session.commit()

    asyncio.run(put())


@pytest.mark.parametrize("status", ["running", "applied"])
def test_a_rollout_an_automatic_fix_is_still_checking_is_left_to_it(
    client: TestClient, world: dict[str, Any], status: str
) -> None:
    fixing(status)
    rolled_out(minutes=-1, manager="kubeiq-apply-fix")
    crash = diagnosis(WEB)
    scan(0, crash)
    scan(3, crash)
    assert verdicts() == [("watching", None)] and world["alerts"] == []
    fixing("fixed")  # it ended well, and the workload broke after that: a real regression
    scan(5, crash)
    assert verdicts()[0][0] == "regressed" and len(world["alerts"]) == 1


def test_an_automatic_fix_that_never_ends_does_not_hold_the_verdict_for_good(
    client: TestClient, world: dict[str, Any]
) -> None:
    fixing("applied")
    rolled_out(minutes=-1)
    scan(0)
    scan(5, diagnosis(WEB))
    assert verdicts() == [("watching", None)]
    scan(30, diagnosis(WEB))
    assert verdicts()[0][0] == "regressed"


@pytest.mark.parametrize("status", ["applying", "applied"])
def test_a_rollout_right_sizing_is_still_watching_is_left_to_it(
    client: TestClient, world: dict[str, Any], status: str
) -> None:
    async def put(status: str) -> None:
        async with get_sessionmaker()() as session:
            row = await session.get(CostChange, "c1") or CostChange(
                id="c1", cluster_id=CLUSTER, namespace="shop", kind="Deployment", name="web"
            )
            row.status, row.watch_until = status, NOW + timedelta(minutes=90)
            session.add(row)
            await session.commit()

    asyncio.run(put(status))
    rolled_out(minutes=-1)
    scan(5, diagnosis(WEB))
    scan(45, diagnosis(WEB))  # longer than a rollout is watched otherwise
    assert verdicts() == [("watching", None)] and world["alerts"] == []
    asyncio.run(put("kept"))
    scan(46, diagnosis(WEB))
    assert verdicts()[0][0] == "regressed"


def test_a_verdict_waits_in_the_outbox_and_not_in_the_scan(
    client: TestClient, world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Quiet hours or a slow channel neither lose it nor hold up Watch."""
    monkeypatch.setattr(service.outbox, "put", PUT)
    rolled_out(minutes=-1)
    scan(5, diagnosis(WEB))

    async def waiting() -> list[AlertOutbox]:
        async with get_sessionmaker()() as session:
            return list((await session.scalars(select(AlertOutbox))).all())

    (row,) = asyncio.run(waiting())
    assert row.sent_at is None and row.alert["rule"] == "rollout.regressed"


def test_the_reason_of_a_verdict_needs_the_investigate_permission(
    client: TestClient, world: dict[str, Any]
) -> None:
    rolled_out(minutes=-1)
    scan(5, diagnosis(WEB))
    (shown,) = service.kept(checks(), lambda verb, ns: True)
    assert shown.detail and "DATABASE_URL" in shown.detail
    (shown,) = service.kept(checks(), lambda verb, ns: verb == "read")
    assert shown.verdict == "regressed" and shown.detail is None
    assert service.kept(checks(), lambda verb, ns: verb == "investigate") == []


def test_what_was_broken_before_is_not_blamed_on_the_rollout(
    client: TestClient, world: dict[str, Any]
) -> None:
    crash = diagnosis(WEB)
    scan(-20, crash)  # failing long before
    rolled_out(minutes=-1)
    rolled_out("Deployment/shop/api", minutes=-1)
    scan(0, crash, diagnosis("Deployment/shop/api"))
    scan(5, crash)  # api recovered
    scan(11)  # web recovered too
    found = {c.workload: (c.verdict, c.detail) for c in checks()}
    assert found[WEB][0] == "healthy" and found[WEB][1].startswith(
        "It was failing before this rollout and is healthy now"
    )
    # api broke at the scan that first saw the rollout, then recovered: quiet for long enough.
    assert found["Deployment/shop/api"][0] == "healthy"

    rolled_out("Deployment/shop/cart", minutes=20)
    cart = diagnosis("Deployment/shop/cart")
    scan(15, cart)
    scan(21, cart)
    scan(31, cart)
    assert {c.workload: c.verdict for c in checks()}["Deployment/shop/cart"] == "inconclusive"


def test_a_rollout_first_seen_after_it_fixed_the_workload(
    client: TestClient, world: dict[str, Any]
) -> None:
    scan(-20, diagnosis(WEB))
    rolled_out(minutes=-1)
    scan(0)  # the same scan sees the rollout and closes the incident
    scan(10)
    assert (verdicts()[0][1] or "").startswith("It was failing before this rollout and is healthy")


def test_when_kubeiq_cannot_tell_it_says_so(client: TestClient, world: dict[str, Any]) -> None:
    rolled_out(minutes=5)
    blind = [Gap(collector="pods", error="timeout")]
    scan(12, gaps=blind)
    assert verdicts() == [("watching", None)]  # a blind scan decides nothing
    scan(36, gaps=blind)
    assert verdicts()[0] == (
        "inconclusive",
        "KubeiQ could not read the cluster well enough to tell",
    )

    world["status"]["api"] = Rollout(
        False, "The rollout has not finished: 1 of 3 pods are new", False
    )
    world["status"]["cart"] = Rollout(False, "The Deployment is paused", True)
    world["status"]["old"] = None
    for name in ("api", "cart", "old"):
        rolled_out(f"Deployment/shop/{name}", minutes=40)
    scan(41)
    found = {c.workload.split("/")[-1]: (c.verdict, c.detail) for c in checks()}
    assert found["api"] == ("watching", None)
    assert found["cart"] == ("inconclusive", "The Deployment is paused")
    assert found["old"] == ("inconclusive", "The workload was deleted")
    scan(71)
    api = {c.workload.split("/")[-1]: (c.verdict, c.detail) for c in checks()}["api"]
    assert api == ("inconclusive", "The rollout has not finished: 1 of 3 pods are new")


def test_a_newer_rollout_replaces_the_one_being_watched(
    client: TestClient, world: dict[str, Any]
) -> None:
    rolled_out(minutes=-1)
    scan(0)
    rolled_out(minutes=3)
    scan(5)
    assert [v for v, _ in verdicts()] == ["inconclusive", "watching"]
    assert "newer rollout" in (verdicts()[0][1] or "")
    assert not world["alerts"]  # nothing to say about a rollout nobody runs any more


def argo_app() -> App:
    return App(
        tool="argocd",
        kind="Application",
        namespace="argocd",
        name="shop-web",
        sync="synced",
        health="degraded",
        source=Source(kind="git", repo="https://github.com/acme/deploy", path="apps/shop"),
        revision=SHA,
        resources=[Resource(kind="Deployment", namespace="shop", name="web", group="apps")],
        history=[Delivery(revision=SHA, at=at(-1), started=at(-1.1))],
    )


def recorded(action: str) -> list[str]:
    async def rows() -> list[str]:
        async with get_sessionmaker()() as session:
            found = await session.scalars(select(AuditEvent).where(AuditEvent.action == action))
            return [str(r.detail) for r in found.all()]

    return asyncio.run(rows())


def test_the_verdict_names_the_commit_and_is_posted_on_its_pull_request(
    client: TestClient, world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    git = FakeGit()
    git.install(monkeypatch)
    service.git.forget()
    repo = git.repo()
    repo.commits.insert(
        0,
        {
            "sha": SHA,
            "message": "Bump web to 1.5.0",
            "author": "dana",
            "paths": [],
            "at": "2026-12-21T09:00:00Z",
        }
        | {"branch": "main"},
    )
    repo.pulls.append({"number": 7, "title": "Bump web", "state": "merged", "commits": [SHA]})
    world["apps"].append(argo_app())
    body = {"name": "Deploy", "provider": "github", "token": TOKEN}
    body |= {"owners": ["acme"], "clusters": [CLUSTER]}
    connection = client.post("/api/v1/settings/git", json=body).json()

    rolled_out(minutes=-1, manager="argocd-controller")
    crash = diagnosis(WEB, root_cause="Cannot reach postgres://shop:hunter22@db/shop")
    scan(5, crash)
    check = checks()[0]
    source = check.change["source"]
    assert check.verdict == "regressed" and "hunter22" not in (check.detail or "")
    assert source["commit"] == SHA and source["pull_number"] == 7 and source["exact"]
    assert "synced by Argo CD from commit b54893d (Bump web to 1.5.0)" in world["alerts"][0].text
    assert not repo.comments  # the connection may only read

    client.put(f"/api/v1/settings/git/{connection['id']}", json=body | {"pull_requests": True})
    rolled_out("Deployment/shop/web", minutes=6, manager="argocd-controller")
    world["apps"][0].history.insert(0, Delivery(revision=SHA, at=at(6), started=at(5.9)))
    service.gitops.forget()
    scan(7)
    scan(17)
    number, text = repo.comments[0]
    assert number == 7 and "KubeiQ checked the rollout: Healthy" in text
    assert "Deployment web in shop, cluster `staging`" in text
    scan(22)
    assert len(repo.comments) == 1  # once
    assert recorded("git.comment") == [
        "Rollout verdict (healthy) on request 7 in github.com/acme/deploy"
    ]


def test_people_see_the_rollouts_of_what_they_may_read(
    client: TestClient, world: dict[str, Any]
) -> None:
    project(client)
    rolled_out(minutes=-1)
    rolled_out("Deployment/billing/ledger", minutes=-1)
    scan(0)
    scan(10)
    everything = client.get("/api/v1/rollouts", params={"cluster_id": CLUSTER}).json()
    assert {r["workload"] for r in everything} == {WEB, "Deployment/billing/ledger"}
    assert everything[0]["verdict"] == "healthy" and everything[0]["title"].startswith("The image")

    member(client, "dev", ["shop"])
    dev = sign_in(client, "dev", "dev-password")
    mine = dev.get("/api/v1/rollouts", params={"cluster_id": CLUSTER}).json()
    assert [r["workload"] for r in mine] == [WEB]
    one = dev.get("/api/v1/rollouts", params={"cluster_id": CLUSTER, "workload": WEB}).json()
    assert len(one) == 1
    other = {"cluster_id": CLUSTER, "namespace": "billing"}
    assert dev.get("/api/v1/rollouts", params=other).status_code == 403
    assert dev.get("/api/v1/rollouts", params={"cluster_id": "upload:x/y"}).status_code == 403


def test_a_failure_in_here_never_reaches_watch(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(service, "begin", broken)
    scan(0)  # does not raise
    assert datetime.now(UTC) > NOW


@pytest.mark.parametrize("failing", [True, False])
def test_a_rollout_first_seen_long_after_it_happened_is_not_judged(
    client: TestClient, world: dict[str, Any], failing: bool
) -> None:
    # A new cluster, Watch just turned on, or KubeiQ was down: 95 minutes nobody watched.
    rolled_out(minutes=-95)
    rolled_out("Deployment/shop/api", minutes=-11)
    found = [diagnosis(WEB), diagnosis("Deployment/shop/api")] if failing else []
    scan(0, *found)
    scan(5, *found)
    scan(10, *found)
    assert verdicts() == [("inconclusive", service.NOT_WATCHING)] * 2
    assert all(c.decided_at for c in checks())
    assert not world["alerts"]


def test_healthy_counts_only_the_time_kubeiq_watched(
    client: TestClient, world: dict[str, Any]
) -> None:
    rolled_out(minutes=-8)  # seen late, but within two scans
    scan(0)
    scan(5)
    assert verdicts() == [("watching", None)]  # 13 minutes old, watched for 5
    scan(10)
    assert verdicts() == [
        ("healthy", "Every pod runs the new version and nothing failed for 10 minutes")
    ]


def test_a_slower_watch_waits_longer_before_calling_a_rollout_unwatched() -> None:
    assert service.late_after(timedelta(minutes=5)) == timedelta(minutes=10)
    assert service.late_after(timedelta(minutes=1)) == timedelta(minutes=2)
    assert service.late_after(timedelta(hours=6)) == service.GIVE_UP


def test_more_rollouts_than_one_scan_takes_are_checked_by_the_next(
    client: TestClient, world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "MAX_NEW", 3)
    for index in range(5):
        rolled_out(f"Deployment/shop/w{index}", minutes=-5 + index)
    scan(0)
    assert [c.workload[-2:] for c in checks()] == ["w0", "w1", "w2"]  # the oldest first
    scan(1)
    assert [c.workload[-2:] for c in checks()] == ["w0", "w1", "w2", "w3", "w4"]
    assert {c.verdict for c in checks()} == {"watching"}


def test_a_rollout_that_waited_for_its_turn_was_watched(
    client: TestClient, world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """With more rollouts than one scan takes, the last ones are opened long after they
    happened. A scan saw them in time, so they are not "KubeiQ was not watching"."""
    monkeypatch.setattr(service, "MAX_NEW", 2)
    for index in range(6):
        rolled_out(f"Deployment/shop/w{index}", minutes=-3 + index / 10)
    scan(0)
    scan(6)
    assert [c.verdict for c in checks()] == ["watching"] * 4
    # One that no scan saw in time: the journal learns of it now, 15 minutes after.
    rolled_out("Deployment/shop/late", minutes=-3.5)
    scan(12, diagnosis("Deployment/shop/w5"))
    found = {c.workload.rsplit("/", 1)[1]: (c.verdict, c.detail) for c in checks()}
    assert found["late"] == ("inconclusive", service.NOT_WATCHING)
    assert found["w4"] == ("watching", None)  # 15 minutes old, watched since this scan
    assert found["w5"][0] == "regressed"  # and judged like any other
    assert found["w0"][0] == "healthy" and not service._waiting
    scan(22)
    assert {c.workload[-2:]: c.verdict for c in checks()}["w4"] == "healthy"
    # What another process, or this one before a restart, left waiting is not known here.
    for index in range(3):
        rolled_out(f"Deployment/shop/x{index}", minutes=30 + index / 10)
    scan(31)
    assert len(service._waiting) == 1
    service._waiting.clear()
    scan(45)
    assert {c.workload[-2:]: c.detail for c in checks()}["x2"] == service.NOT_WATCHING


def test_one_failed_alert_does_not_lose_the_others(
    client: TestClient, world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []

    async def put(session: Any, alert: Alert, now: datetime | None = None) -> bool:
        if not sent:
            sent.append("failed")
            raise RuntimeError("the database is busy")
        sent.append(alert.title)
        return True

    monkeypatch.setattr(service.outbox, "put", put)
    rolled_out(minutes=-2)
    rolled_out("Deployment/shop/api", minutes=-2)
    scan(0, diagnosis(WEB), diagnosis("Deployment/shop/api"))
    assert [v for v, _ in verdicts()] == ["regressed", "regressed"]
    assert len(sent) == 2 and sent[1].startswith("Rollout made it worse")


def test_a_check_another_process_decided_is_left_alone(
    client: TestClient, world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    database = tmp_path / "test.db"
    if not database.exists():
        pytest.skip("needs the SQLite test database")
    rolled_out(minutes=-2)
    scan(0)

    def status(api: Any, target: Any) -> Rollout | None:
        # The other replica decides between this one's read and its write.
        with sqlite3.connect(database) as other:
            other.execute("UPDATE rollout_checks SET verdict = 'healthy', detail = 'theirs'")
        return DONE

    monkeypatch.setattr(service, "_status", status)
    scan(5, diagnosis(WEB))
    assert verdicts() == [("healthy", "theirs")]
    assert not world["alerts"]  # the other one tells


def test_where_a_rollout_came_from_is_looked_up_within_a_time_limit(
    client: TestClient, world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    looked: list[str] = []

    async def slow(session: Any, api: Any, cluster_id: str, change: Change, org: str) -> None:
        looked.append(change.ref)
        await asyncio.sleep(0.2)

    monkeypatch.setattr(service, "_delivered", slow)
    monkeypatch.setattr(service, "LOOKUP_SECONDS", 0.5)
    for index in range(12):
        rolled_out(f"Deployment/shop/w{index}", minutes=-1)
    started = time.monotonic()
    scan(0)
    assert time.monotonic() - started < 2.0  # 12 lookups in a row would take 2.4 seconds
    assert len(checks()) == 12  # every check is open all the same
    assert 1 <= len(looked) <= 3
    scan(5)  # the rest is tried again while a check is watched
    assert len(looked) > 3


def test_the_limit_counts_only_rollouts_the_caller_may_read(
    client: TestClient, world: dict[str, Any]
) -> None:
    project(client)
    rolled_out(minutes=-3)
    for index in range(3):
        rolled_out(f"Deployment/billing/b{index}", minutes=-2)  # newer, and not the caller's
    scan(0)
    member(client, "dev", ["shop"])
    dev = sign_in(client, "dev", "dev-password")
    mine = dev.get("/api/v1/rollouts", params={"cluster_id": CLUSTER, "limit": 2}).json()
    assert [r["workload"] for r in mine] == [WEB]


def test_checks_belong_to_an_organisation(client: TestClient, world: dict[str, Any]) -> None:
    rolled_out(minutes=-1)
    scan(0)

    async def run() -> tuple[int, int, int]:
        async with get_sessionmaker()() as session:
            ours = await service.recent(session, CLUSTER)
            theirs = await service.recent(session, CLUSTER, org_id="other")
            judged = await service.judge(session, None, report(), at(20), org_id="other")  # type: ignore[arg-type]
            return len(ours), len(theirs), len(judged)

    assert asyncio.run(run()) == (1, 0, 0)
    assert checks()[0].org_id == "default" and checks()[0].verdict == "watching"
