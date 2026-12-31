"""Cluster Cost: sleep schedules for namespaces that are not production (ADR 0065)."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kubeiq.clusters.registry import get_registry
from kubeiq.db.models import CostSleep
from kubeiq.db.session import get_sessionmaker
from kubeiq.fixes import live
from kubeiq.products.cost import sleep
from tests.fake_cluster import FakeCluster, refused
from tests.fake_cost import Cluster
from tests.fake_cost import cost_cluster as cost_cluster
from tests.test_api_tokens import CLUSTER, member, sign_in
from tests.test_cost_apply import reader_of

DEPLOYMENTS = "/apis/apps/v1/namespaces/shop/deployments"
STATEFULSETS = "/apis/apps/v1/namespaces/shop/statefulsets"
NIGHT = datetime(2026, 12, 31, 20, tzinfo=UTC)  # a Thursday
MORNING = datetime(2027, 1, 1, 9, tzinfo=UTC)
OFFICE = {
    "cluster_id": CLUSTER,
    "namespace": "shop",
    "days": [0, 1, 2, 3, 4],
    "wake_at": "08:00",
    "sleep_at": "18:00",
    "timezone": "UTC",
}


def workload(
    name: str, replicas: int | None = 2, kind: str = "Deployment", **notes: str
) -> dict[str, Any]:
    meta: dict[str, Any] = {"name": name, "namespace": "shop", "uid": f"uid-{name}"}
    if notes:
        meta["annotations"] = {
            key.replace("__", "/").replace("_", "."): v for key, v in notes.items()
        }
    spec = {} if replicas is None else {"replicas": replicas}
    return {"apiVersion": "apps/v1", "kind": kind, "metadata": meta, "spec": spec}


@pytest.fixture
def shop(monkeypatch: pytest.MonkeyPatch, cost_cluster: Cluster) -> FakeCluster:
    """web (2), api (replicas not set: 1), db (a StatefulSet, 1), and three that must stay:
    one already at zero, one Argo CD manages and one marked to never sleep."""
    deployments = [
        workload("web"),
        workload("api", None),
        workload("parked", 0),
        workload("synced", 3, argocd_argoproj_io__instance="shop"),
        workload("pinned", 1, kubeiq_io__sleep="never"),
    ]
    sets = [workload("db", 1, "StatefulSet")]
    fake = FakeCluster(
        *((f"{DEPLOYMENTS}/{d['metadata']['name']}", d) for d in deployments),
        *((f"{STATEFULSETS}/{s['metadata']['name']}", s) for s in sets),
    )
    monkeypatch.setattr(live, "request", fake.request)

    def listed(prefix: str) -> list[dict[str, Any]]:
        return [obj for path, obj in fake.objects.items() if path.startswith(prefix + "/")]

    real = cost_cluster.get_json

    def get_json(api: Any, path: str, *args: Any) -> dict[str, Any]:
        if path in (DEPLOYMENTS, STATEFULSETS):
            return {"items": listed(path)}
        return real(api, path, *args)

    monkeypatch.setattr("kubeiq.core.k8s.get_json", get_json)
    return fake


@pytest.fixture
def editor(client: TestClient) -> TestClient:
    member(client, "ed", ["shop"], role="editor")
    client.put("/api/v1/settings/changes", json={"enabled": True})
    return sign_in(client, "ed", "ed-password")


def run(now: datetime) -> None:
    asyncio.run(sleep.run_once(get_registry(), now))


def replicas(fake: FakeCluster) -> dict[str, Any]:
    return {
        path.rsplit("/", 1)[1]: obj["spec"].get("replicas") for path, obj in fake.objects.items()
    }


def scheduled(browser: TestClient, **more: Any) -> dict[str, Any]:
    got = browser.post("/api/v1/cost/sleep", json={**OFFICE, **more})
    assert got.status_code == 201, got.text
    return dict(got.json())


def listed(browser: TestClient) -> dict[str, Any]:
    got = browser.get("/api/v1/cost/sleep", params={"cluster_id": CLUSTER})
    assert got.status_code == 200, got.text
    return dict(got.json())


def row(**fields: Any) -> CostSleep:
    return CostSleep(**{**{k: v for k, v in OFFICE.items() if k != "cluster_id"}, **fields})


def test_the_clock() -> None:
    office = row()
    assert sleep.awake(office, datetime(2026, 12, 31, 8, tzinfo=UTC))
    assert sleep.awake(office, datetime(2026, 12, 31, 17, 59, tzinfo=UTC))
    assert not sleep.awake(office, datetime(2026, 12, 31, 18, tzinfo=UTC))
    assert not sleep.awake(office, datetime(2027, 1, 2, 12, tzinfo=UTC))  # Saturday
    assert sleep.next_change(office, NIGHT) == datetime(2027, 1, 1, 8, tzinfo=UTC)
    # Friday evening: asleep until Monday morning.
    friday = datetime(2027, 1, 1, 19, tzinfo=UTC)
    assert sleep.next_change(office, friday) == datetime(2027, 1, 4, 8, tzinfo=UTC)
    assert sleep.asleep_share(office) == pytest.approx(1 - 50 / 168)

    # The hours are the namespace's own: 08:00 in Cairo is 06:00 UTC in winter.
    cairo = row(timezone="Africa/Cairo")
    assert sleep.awake(cairo, datetime(2026, 12, 31, 6, tzinfo=UTC))
    assert not sleep.awake(cairo, datetime(2026, 12, 31, 16, tzinfo=UTC))

    # A night shift: awake from Friday 22:00 to Saturday 06:00, though Saturday is not a day.
    night = row(days=[4], wake_at="22:00", sleep_at="06:00")
    assert sleep.awake(night, datetime(2027, 1, 1, 23, tzinfo=UTC))
    assert sleep.awake(night, datetime(2027, 1, 2, 5, tzinfo=UTC))
    assert not sleep.awake(night, datetime(2027, 1, 2, 6, tzinfo=UTC))
    assert not sleep.awake(night, datetime(2027, 1, 1, 5, tzinfo=UTC))
    assert sleep.asleep_share(night) == pytest.approx(1 - 8 / 168)


def test_a_schedule_goes_through_the_gate(client: TestClient, shop: FakeCluster) -> None:
    member(client, "ed", ["shop"], role="editor")
    ed = sign_in(client, "ed", "ed-password")
    off = ed.post("/api/v1/cost/sleep", json=OFFICE)
    assert off.status_code == 403 and "turned off" in off.json()["detail"]
    client.put("/api/v1/settings/changes", json={"enabled": True})

    reader = reader_of(client)
    assert reader.post("/api/v1/cost/sleep", json=OFFICE).status_code == 403
    assert ed.post("/api/v1/cost/sleep", json={**OFFICE, "namespace": "other"}).status_code == 403

    for bad in (
        {"timezone": "Mars/Olympus"},
        {"days": [7]},
        {"days": []},
        {"wake_at": "8am"},
        {"wake_at": "18:00"},
    ):
        assert ed.post("/api/v1/cost/sleep", json={**OFFICE, **bad}).status_code == 422, bad
    system = client.post("/api/v1/cost/sleep", json={**OFFICE, "namespace": "kube-system"})
    assert system.status_code == 422 and "cannot sleep" in system.json()["detail"]
    own = client.post("/api/v1/cost/sleep", json={**OFFICE, "namespace": "kubeiq"})
    assert own.status_code == 422 and "where KubeiQ runs" in own.json()["detail"]

    made = scheduled(ed)
    assert made["state"] == "awake" and made["username"] == "ed" and made["paused"] is None
    assert ed.post("/api/v1/cost/sleep", json=OFFICE).status_code == 409
    assert [s["namespace"] for s in listed(reader)["schedules"]] == ["shop"]
    assert reader.delete(f"/api/v1/cost/sleep/{made['id']}").status_code == 403
    assert reader.post(f"/api/v1/cost/sleep/{made['id']}/wake", json={}).status_code == 403
    assert shop.writes == 0

    log = client.get("/api/v1/audit").json()
    mine = [e for e in log if e["action"] == sleep.SET]
    assert any(e["ok"] and "Mon, Tue, Wed, Thu, Fri 08:00 to 18:00" in e["detail"] for e in mine)
    assert sum(1 for e in mine if not e["ok"]) >= 3  # every refused attempt is on record


def test_never_on_a_production_cluster(
    client: TestClient, editor: TestClient, shop: FakeCluster
) -> None:
    made = scheduled(editor)
    client.put(
        "/api/v1/settings/clusters/meta",
        json={"cluster_id": CLUSTER, "labels": [{"name": "production", "color": "red"}]},
    )
    # A schedule made before the cluster was production does nothing any more.
    run(NIGHT)
    assert shop.writes == 0
    found = listed(editor)
    assert found["production"] and "production" in found["schedules"][0]["paused"]
    assert editor.delete(f"/api/v1/cost/sleep/{made['id']}").status_code == 204
    refused = editor.post("/api/v1/cost/sleep", json=OFFICE)
    assert refused.status_code == 422 and "production" in refused.json()["detail"]


def test_the_namespace_sleeps_at_night_and_wakes_in_the_morning(
    client: TestClient, editor: TestClient, shop: FakeCluster
) -> None:
    scheduled(editor)
    run(NIGHT - timedelta(hours=3))
    assert shop.writes == 0  # office hours

    run(NIGHT)
    assert replicas(shop) == {"web": 0, "api": 0, "db": 0, "parked": 0, "synced": 3, "pinned": 1}
    web = shop.objects[f"{DEPLOYMENTS}/web"]["metadata"]["annotations"]
    assert web[sleep.HELD] == "2"  # enough to undo it with kubectl
    assert shop.objects[f"{DEPLOYMENTS}/api"]["metadata"]["annotations"][sleep.HELD] == "1"
    now = listed(editor)["schedules"][0]
    assert now["state"] == "asleep"
    assert {(h["name"], h["replicas"]) for h in now["held"]} == {("web", 2), ("api", 1), ("db", 1)}
    assert {s["name"]: s["reason"] for s in now["skipped"]} == {
        "synced": "Argo CD manages it and would start it again",
        "pinned": "Marked to never sleep",
    }
    writes = shop.writes
    run(NIGHT + timedelta(hours=1))
    assert shop.writes == writes  # once, not every minute

    # KubeiQ does not call what it put to sleep "scaled to zero and forgotten".
    savings = editor.get("/api/v1/cost/savings", params={"cluster_id": CLUSTER}).json()
    assert not [f for f in savings["findings"] if f["kind"] == "zero_replicas"]

    run(MORNING)
    assert replicas(shop) == {"web": 2, "api": 1, "db": 1, "parked": 0, "synced": 3, "pinned": 1}
    assert sleep.HELD not in shop.objects[f"{DEPLOYMENTS}/web"]["metadata"]["annotations"]
    now = listed(editor)["schedules"][0]
    assert now["state"] == "awake" and now["held"] == [] and now["skipped"] == []

    log = client.get("/api/v1/audit").json()
    slept = next(e for e in log if e["action"] == sleep.SLEEP)
    assert slept["username"] == "KubeiQ" and slept["ok"]
    assert "Put 3 workloads to sleep" in slept["detail"] and "set by ed" in slept["detail"]
    assert "Left 2 running" in slept["detail"]
    woke = next(e for e in log if e["action"] == sleep.WAKE)
    assert woke["username"] == "KubeiQ" and "Woke 3 workloads (as scheduled)" in woke["detail"]


def test_waking_leaves_alone_what_people_changed(editor: TestClient, shop: FakeCluster) -> None:
    scheduled(editor)
    run(NIGHT)
    # Someone needed web at night and started one pod. Someone else deleted db.
    shop.objects[f"{DEPLOYMENTS}/web"]["spec"]["replicas"] = 1
    shop.touch(f"{DEPLOYMENTS}/web")
    del shop.objects[f"{STATEFULSETS}/db"]
    run(MORNING)
    assert replicas(shop)["web"] == 1 and replicas(shop)["api"] == 1
    assert sleep.HELD not in shop.objects[f"{DEPLOYMENTS}/web"]["metadata"]["annotations"]
    assert listed(editor)["schedules"][0]["state"] == "awake"


def test_a_workload_that_will_not_wake_is_tried_again(
    editor: TestClient, shop: FakeCluster
) -> None:
    scheduled(editor)
    run(NIGHT)

    def webhook(dry: bool) -> None:
        raise refused(422, "quota exceeded")

    shop.before = webhook
    run(MORNING)
    now = listed(editor)["schedules"][0]
    assert (
        now["state"] == "asleep" and len(now["held"]) == 3 and "could not be woken" in now["paused"]
    )
    shop.before = None
    run(MORNING + timedelta(minutes=1))
    now = listed(editor)["schedules"][0]
    assert now["state"] == "awake" and now["paused"] is None
    assert replicas(shop)["web"] == 2


def test_savings_count_the_hours_asleep(editor: TestClient, shop: FakeCluster) -> None:
    made = scheduled(editor)
    run(NIGHT)

    async def priced() -> None:
        async with get_sessionmaker()() as session:
            found = await session.get(CostSleep, made["id"])
            assert found is not None
            found.hourly = 0.5  # what shop cost an hour as it fell asleep
            await session.commit()

    asyncio.run(priced())
    run(MORNING)  # 13 hours later
    now = listed(editor)["schedules"][0]
    assert now["saved"] == pytest.approx(6.5)
    assert now["asleep_share"] == pytest.approx(1 - 50 / 168)


def test_turning_changes_off_pauses_every_schedule(
    client: TestClient, editor: TestClient, shop: FakeCluster
) -> None:
    scheduled(editor)
    client.put("/api/v1/settings/changes", json={"enabled": False})
    run(NIGHT)
    assert shop.writes == 0
    assert "turned off" in listed(editor)["schedules"][0]["paused"]


def test_wake_now_holds_for_some_hours(
    client: TestClient, editor: TestClient, shop: FakeCluster
) -> None:
    # Awake one minute a week, on a day that is not near: asleep whenever this test runs.
    far = (datetime.now(UTC).weekday() + 3) % 7
    made = scheduled(editor, days=[far], wake_at="00:00", sleep_at="00:01")
    now = datetime.now(UTC)
    run(now)
    assert replicas(shop)["web"] == 0

    woken = editor.post(f"/api/v1/cost/sleep/{made['id']}/wake", json={"hours": 2})
    assert woken.status_code == 200, woken.text
    assert woken.json()["state"] == "awake" and woken.json()["awake_until"]
    assert replicas(shop)["web"] == 2
    by_hand = next(e for e in client.get("/api/v1/audit").json() if e["action"] == sleep.WAKE)
    assert by_hand["username"] == "ed" and "kept awake by hand" in by_hand["detail"]
    run(now + timedelta(hours=1))
    assert replicas(shop)["web"] == 2  # still held awake
    run(now + timedelta(hours=2, minutes=1))
    assert replicas(shop)["web"] == 0  # and back to the schedule


def test_removing_a_schedule_wakes_the_namespace_first(
    editor: TestClient, shop: FakeCluster
) -> None:
    far = (datetime.now(UTC).weekday() + 3) % 7
    made = scheduled(editor, days=[far], wake_at="00:00", sleep_at="00:01")
    run(datetime.now(UTC))
    assert replicas(shop)["web"] == 0
    assert editor.delete(f"/api/v1/cost/sleep/{made['id']}").status_code == 204
    assert replicas(shop) == {"web": 2, "api": 1, "db": 1, "parked": 0, "synced": 3, "pinned": 1}
    assert listed(editor)["schedules"] == []


def test_turning_a_schedule_off_wakes_the_namespace(editor: TestClient, shop: FakeCluster) -> None:
    far = (datetime.now(UTC).weekday() + 3) % 7
    hours = {"days": [far], "wake_at": "00:00", "sleep_at": "00:01"}
    made = scheduled(editor, **hours)
    run(datetime.now(UTC))
    off = editor.put(f"/api/v1/cost/sleep/{made['id']}", json={**OFFICE, **hours, "enabled": False})
    assert off.status_code == 200 and off.json()["state"] == "awake"
    assert off.json()["next_change"] is None and replicas(shop)["web"] == 2
    moved = editor.put(f"/api/v1/cost/sleep/{made['id']}", json={**OFFICE, "namespace": "lab"})
    assert moved.status_code == 422
