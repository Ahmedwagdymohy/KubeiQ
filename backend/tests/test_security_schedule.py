"""Scans on a schedule (ADR 0035): when they run, who starts them, and what is kept of them."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.clusters.base import ClusterStatus
from kubeiq.clusters.registry import ClusterRegistry, get_registry
from kubeiq.db.models import SecurityItem, SecurityScan, SecuritySchedule
from kubeiq.db.session import get_sessionmaker
from kubeiq.products.security import schedule, service
from kubeiq.products.security.models import Check, Finding, ScanResult, Target, ToolRun
from tests.test_security import CLUSTER, KUBECONFIG, _viewer

NOW = datetime(2026, 12, 21, 9, 20, tzinfo=UTC)  # a Monday
PATH = "/api/v1/security/schedule"
PARAMS = {"cluster_id": CLUSTER}


def plan(mode: str = "daily", **more: Any) -> schedule.ScheduleIn:
    return schedule.ScheduleIn(mode=mode, **more)  # type: ignore[arg-type]


def db[T](work: Callable[[AsyncSession], Awaitable[T]]) -> T:
    async def run() -> T:
        async with get_sessionmaker()() as session:
            return await work(session)

    return asyncio.run(run())


# --- When --------------------------------------------------------------------------------------


def test_each_cluster_has_its_own_minute() -> None:
    offsets = [schedule.offset(f"gke:p/z/{i}") for i in range(50)]
    assert all(timedelta(0) <= o < schedule.SPREAD for o in offsets)
    assert len({o // timedelta(minutes=5) for o in offsets}) == 6  # over the whole half hour
    assert schedule.offset(CLUSTER) == schedule.offset(CLUSTER)


def test_daily_and_weekly_in_a_time_zone() -> None:
    place = schedule.offset(CLUSTER)
    cairo = plan(hour=2, timezone="Africa/Cairo")  # UTC+2 in winter
    assert schedule.next_run(cairo, CLUSTER, NOW) == datetime(2026, 12, 22, tzinfo=UTC) + place
    # Later today still counts as today.
    tonight = plan(hour=23)
    assert (
        schedule.next_run(tonight, CLUSTER, NOW) == datetime(2026, 12, 21, 23, tzinfo=UTC) + place
    )
    sunday = plan("weekly", hour=5, weekday=6)
    assert schedule.next_run(sunday, CLUSTER, NOW) == datetime(2026, 12, 27, 5, tzinfo=UTC) + place
    monday_gone = plan("weekly", hour=5, weekday=0)
    assert (
        schedule.next_run(monday_gone, CLUSTER, NOW)
        == datetime(2026, 12, 28, 5, tzinfo=UTC) + place
    )
    assert schedule.next_run(plan("off"), CLUSTER, NOW) is None


@pytest.mark.parametrize(
    ("day", "hour"),
    [(datetime(2026, 3, 28, tzinfo=UTC), 2), (datetime(2026, 10, 24, tzinfo=UTC), 2)],
)
def test_the_day_the_clocks_change_has_one_scan(day: datetime, hour: int) -> None:
    """In Berlin 02:00 does not exist on 29 March 2026 and comes twice on 25 October."""
    berlin = plan(hour=hour, timezone="Europe/Berlin")
    runs, now = [], day
    for _ in range(4):
        found = schedule.next_run(berlin, CLUSTER, now)
        assert found is not None and found > now
        runs.append(found)
        now = found
    days = [r.astimezone(ZoneInfo("Europe/Berlin")).date() for r in runs]
    assert len(set(days)) == 4 and days == sorted(days)


def test_every_few_hours_keeps_its_rhythm_and_skips_what_was_missed() -> None:
    every = plan("hours", every=6)
    first = schedule.next_run(every, CLUSTER, NOW)
    assert first == NOW + schedule.offset(CLUSTER)
    assert schedule.next_run(every, CLUSTER, NOW + timedelta(minutes=1), NOW) == NOW + timedelta(
        hours=6
    )
    # Off for 25 hours: four were missed, the next is the one after now.
    later = NOW + timedelta(hours=25)
    assert schedule.next_run(every, CLUSTER, later, NOW) == NOW + timedelta(hours=30)


def test_only_real_settings() -> None:
    assert plan(timezone="Asia/Calcutta").timezone == "Asia/Kolkata"  # what Chrome still says
    for wrong in ("Mars/Base", "../../etc/passwd", "/etc/passwd", "Africa", "", "a" * 65):
        with pytest.raises(ValidationError):
            plan(timezone=wrong)
    for more in ({"hour": 24}, {"weekday": 7}, {"every": 0}, {"every": 169}):
        with pytest.raises(ValidationError):
            plan(**more)
    assert plan("weekly", weekday=2, hour=4).said() == "Wednesdays at 04:00 UTC"


# --- Starting them -----------------------------------------------------------------------------


@pytest.fixture
def scans(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A cluster in a project, scans that do nothing, and what the cluster answers."""
    state: dict[str, Any] = {"status": ClusterStatus(reachable=True, can_read=True)}

    async def nothing(*_: Any) -> None:
        return None

    async def check(self: ClusterRegistry, cluster_id: str) -> ClusterStatus:
        return state["status"]  # type: ignore[no-any-return]

    monkeypatch.setattr(service, "run", nothing)
    monkeypatch.setattr(ClusterRegistry, "check", check)
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    scopes = [{"cluster_id": CLUSTER, "namespaces": []}]
    state["project"] = client.post(
        "/api/v1/projects", json={"name": "All", "scopes": scopes, "members": []}
    ).json()["id"]
    return state


def tick(now: datetime) -> str | None:
    return asyncio.run(schedule.tick(get_registry(), now))


def rows() -> list[SecurityScan]:
    async def work(session: AsyncSession) -> list[SecurityScan]:
        found = await session.scalars(select(SecurityScan).order_by(SecurityScan.started_at))
        return list(found.all())

    return db(work)


def finish(status: str = "completed") -> None:
    async def work(session: AsyncSession) -> None:
        for scan in (await session.scalars(select(SecurityScan))).all():
            if scan.status == "running":
                scan.status, scan.finished_at = status, scan.started_at
        await session.commit()

    db(work)


def due(client: TestClient, at: datetime, mode: str = "daily", **more: Any) -> None:
    body = {"cluster_id": CLUSTER, "mode": mode} | more
    assert client.put(PATH, json=body).status_code == 200

    async def work(session: AsyncSession) -> None:
        row = await session.get(SecuritySchedule, ("default", CLUSTER))
        assert row is not None
        row.next_run_at = at
        await session.commit()

    db(work)


def test_a_missed_week_is_made_up_for_once(client: TestClient, scans: dict[str, Any]) -> None:
    now = datetime.now(UTC)
    due(client, now - timedelta(days=7), "hours", every=1)
    assert tick(now) == CLUSTER
    finish()
    assert tick(now) is None and tick(now + timedelta(seconds=30)) is None
    (scan,) = rows()
    assert (scan.trigger, scan.started_by) == ("schedule", "schedule")
    status = client.get("/api/v1/security/status", params=PARAMS).json()
    following = datetime.fromisoformat(status["schedule"]["next_run_at"])
    assert now < following <= now + timedelta(hours=1)
    assert status["last_scheduled"]["status"] == "completed"
    assert status["last_scheduled"]["trigger"] == "schedule"


def test_two_processes_start_one_scan(client: TestClient, scans: dict[str, Any]) -> None:
    now = datetime.now(UTC)
    due(client, now - timedelta(minutes=1))

    async def both() -> list[str | None]:
        registry = get_registry()
        return list(await asyncio.gather(*(schedule.tick(registry, now) for _ in range(4))))

    started = asyncio.run(both())
    assert sorted(s or "" for s in started) == ["", "", "", CLUSTER]
    assert len(rows()) == 1


def test_the_database_allows_one_running_scan(client: TestClient, scans: dict[str, Any]) -> None:
    async def both() -> list[Any]:
        async def one() -> Any:
            async with get_sessionmaker()() as session:
                return await service.start(session, get_registry(), CLUSTER, "admin")

        return list(await asyncio.gather(one(), one(), one(), return_exceptions=True))

    results = asyncio.run(both())
    assert sum(isinstance(r, SecurityScan) for r in results) == 1
    assert sum(isinstance(r, service.ScanBusyError) for r in results) == 2
    # A scan that is due meanwhile gives way, and says so.
    now = datetime.now(UTC)
    due(client, now - timedelta(minutes=1))
    assert tick(now) is None and len(rows()) == 1
    note = client.get("/api/v1/security/status", params=PARAMS).json()["schedule"]["note"]
    assert "counts as this one" in note


def test_a_cluster_that_is_down_is_tried_again(client: TestClient, scans: dict[str, Any]) -> None:
    now = datetime.now(UTC)
    due(client, now - timedelta(minutes=1), "weekly")
    scans["status"] = ClusterStatus(reachable=False, error="The cluster did not answer")
    assert tick(now) is None and rows() == []
    state = client.get("/api/v1/security/status", params=PARAMS).json()["schedule"]
    assert state["note"] == "The cluster did not answer"
    assert datetime.fromisoformat(state["next_run_at"]) == now + schedule.RETRY
    scans["status"] = ClusterStatus(reachable=True, can_read=True)
    assert tick(now + timedelta(minutes=5)) is None
    assert tick(now + schedule.RETRY) == CLUSTER
    state = client.get("/api/v1/security/status", params=PARAMS).json()["schedule"]
    assert state["note"] is None
    assert datetime.fromisoformat(state["next_run_at"]) > now + schedule.RETRY


def test_only_clusters_that_are_in_a_project(client: TestClient, scans: dict[str, Any]) -> None:
    now = datetime.now(UTC)
    due(client, now - timedelta(minutes=1))
    client.delete(f"/api/v1/projects/{scans['project']}")
    assert tick(now) is None and rows() == []


def test_no_more_than_two_at_once(client: TestClient, scans: dict[str, Any]) -> None:
    now = datetime.now(UTC)
    due(client, now - timedelta(minutes=1))

    async def work(session: AsyncSession) -> None:
        for name in ("a", "b"):
            session.add(
                SecurityScan(
                    cluster_id=name, started_by="schedule", trigger="schedule", heartbeat_at=now
                )
            )
        await session.commit()

    db(work)
    assert tick(now) is None
    finish()
    assert tick(now) == CLUSTER


def test_off_means_off_and_saving_again_changes_nothing(
    client: TestClient, scans: dict[str, Any]
) -> None:
    body = {"cluster_id": CLUSTER, "mode": "hours", "every": 12}
    first = client.put(PATH, json=body).json()
    assert client.put(PATH, json=body).json()["next_run_at"] == first["next_run_at"]
    off = client.put(PATH, json=body | {"mode": "off"}).json()
    assert off["next_run_at"] is None and off["every"] == 12
    assert tick(datetime.now(UTC) + timedelta(days=30)) is None
    events = client.get("/api/v1/audit").json()
    said = [e["detail"] for e in events if e["action"] == "security.schedule"]
    assert said == ["Off", "Every 12 hours", "Every 12 hours"]


def test_only_admins_set_it(client: TestClient, scans: dict[str, Any]) -> None:
    client.delete(f"/api/v1/projects/{scans['project']}")
    viewer = _viewer(client, [])  # a viewer of the whole cluster
    body = {"cluster_id": CLUSTER, "mode": "daily"}
    assert viewer.put(PATH, json=body).status_code == 403
    assert TestClient(client.app).put(PATH, json=body).status_code == 401
    assert client.put(PATH, json=body | {"cluster_id": "kubeconfig:nope"}).status_code == 404
    assert client.put(PATH, json=body | {"timezone": "Mars/Base"}).status_code == 422
    assert client.put(PATH, json=body).status_code == 200
    seen = viewer.get("/api/v1/security/status", params=PARAMS).json()["schedule"]
    assert seen["mode"] == "daily"  # everyone may see when it runs


# --- Processes that stop -----------------------------------------------------------------------


def test_a_scan_of_a_live_process_is_left_alone(client: TestClient, scans: dict[str, Any]) -> None:
    now = datetime.now(UTC)

    async def work(session: AsyncSession) -> tuple[int, list[str]]:
        alive = SecurityScan(
            cluster_id="a", started_by="x", started_at=now - timedelta(hours=1), heartbeat_at=now
        )
        gone = SecurityScan(
            cluster_id="b",
            started_by="x",
            started_at=now - timedelta(hours=1),
            heartbeat_at=now - timedelta(minutes=5),
        )
        session.add_all([alive, gone])
        await session.commit()
        swept = await service.sweep(session, now)
        found = await session.execute(
            select(SecurityScan.status)
            .order_by(SecurityScan.cluster_id)
            .execution_options(populate_existing=True)
        )
        return swept, list(found.scalars())

    assert db(work) == (1, ["running", "failed"])


def test_a_scan_that_was_given_up_on_saves_nothing(
    client: TestClient, scans: dict[str, Any]
) -> None:
    async def work(session: AsyncSession) -> tuple[str, int]:
        scan = SecurityScan(cluster_id=CLUSTER, started_by="x", status="failed")
        session.add(scan)
        await session.commit()
        await service.save(scan.id, _result("a"), [_run()], {})
        await session.refresh(scan)
        items = await session.scalar(select(func.count()).select_from(SecurityItem))
        return scan.status, int(items or 0)

    assert db(work) == ("failed", 0)


# --- What is kept ------------------------------------------------------------------------------


def _result(*names: str) -> ScanResult:
    return ScanResult(
        findings=[
            Finding(
                key=n,
                title=n,
                severity="high",
                category="workload",
                target=Target(kind="Deployment", name=n, namespace="shop"),
                checks=[Check(tool="trivy", id="KSV-1", name=n)],
            )
            for n in names
        ]
    )


def _run() -> ToolRun:
    return ToolRun(tool="trivy", version="1", ok=True)


def test_history_is_thinned_and_failures_push_nothing_out(client: TestClient) -> None:
    now = datetime.now(UTC).replace(hour=20)
    data = _result("a").findings[0].model_dump(mode="json")

    async def work(session: AsyncSession) -> None:
        # Two scans a day for 120 days, then twenty that failed.
        for i in range(240):
            scan = SecurityScan(
                cluster_id=CLUSTER,
                started_by="x",
                status="completed",
                started_at=now - timedelta(hours=12 * i + 1),
                score=50,
                summary={"findings": {"critical": 1}, "tools": [{"tool": "x"}]},
                ai_summary={"headline": "x", "summary": "x"},
            )
            session.add(scan)
            await session.flush()
            session.add(
                SecurityItem(scan_id=scan.id, type="finding", position=0, severity="low", data=data)
            )
        for i in range(20):
            session.add(
                SecurityScan(
                    cluster_id=CLUSTER,
                    started_by="x",
                    status="failed",
                    started_at=now - timedelta(minutes=i),
                )
            )
        await session.commit()
        await service.prune(session, CLUSTER, now)

    db(work)
    kept = [s for s in rows() if s.status == "completed"]
    whole = [s for s in kept if s.detailed]
    assert len(whole) == service.KEEP_SCANS and len(rows()) - len(kept) == service.KEEP_FAILED
    thin = [s for s in kept if not s.detailed]
    assert len({s.started_at.date() for s in thin}) == len(thin)  # one for each day
    assert 80 <= len(thin) <= 90 and min(s.started_at for s in thin) > now - timedelta(days=91)
    assert thin[0].summary == {"findings": {"critical": 1}} and thin[0].ai_summary is None

    async def items(session: AsyncSession) -> int:
        return int(await session.scalar(select(func.count()).select_from(SecurityItem)) or 0)

    assert db(items) == service.KEEP_SCANS
    points = client.get("/api/v1/security/overview", params=PARAMS).json()["history"]
    assert len(points) == len(kept) and points[0]["critical"] == 1


def test_removing_a_cluster_removes_its_scans(client: TestClient, scans: dict[str, Any]) -> None:
    due(client, datetime.now(UTC) - timedelta(minutes=1))
    assert tick(datetime.now(UTC)) == CLUSTER
    listed = client.get("/api/v1/settings/kubeconfigs").json()
    assert client.delete(f"/api/v1/settings/kubeconfigs/{listed[0]['id']}").status_code == 204
    assert rows() == []

    async def left(session: AsyncSession) -> int:
        return int(await session.scalar(select(func.count()).select_from(SecuritySchedule)) or 0)

    assert db(left) == 0
