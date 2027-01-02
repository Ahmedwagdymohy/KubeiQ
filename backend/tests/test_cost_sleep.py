"""Cluster Cost: sleep schedules for namespaces that are not production (ADR 0065)."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from kubernetes.client.exceptions import ApiException
from loguru import logger
from sqlalchemy import select

from kubeiq.clusters import home
from kubeiq.clusters.registry import get_registry
from kubeiq.core import products
from kubeiq.db.models import AlertOutbox, AutofixRun, CostSleep
from kubeiq.db.session import get_sessionmaker
from kubeiq.fixes import live
from kubeiq.products.cost import hold, lease, service, sleep
from tests.conftest import kubeiq_lives_in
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
    assert own.status_code == 422 and "where KubeiQ or its agent runs" in own.json()["detail"]
    for ours in ("kubeiq-agent", "kubeiq-node-checks"):
        agent = client.post("/api/v1/cost/sleep", json={**OFFICE, "namespace": ours})
        assert agent.status_code == 422 and "could not wake anything" in agent.json()["detail"]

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


def priced_at(schedule_id: str, hourly: float) -> None:
    """Say what each workload KubeiQ holds cost an hour as it fell asleep."""

    async def write() -> None:
        async with get_sessionmaker()() as session:
            found = await session.get(CostSleep, schedule_id)
            assert found is not None
            found.held = [{**h, "hourly": hourly} for h in found.held]
            found.hourly = hourly * len(found.held)
            await session.commit()

    asyncio.run(write())


def test_savings_count_the_hours_kubeiq_saw_it_asleep(
    editor: TestClient, shop: FakeCluster
) -> None:
    made = scheduled(editor)
    run(NIGHT)
    priced_at(made["id"], 0.25)  # web, api and db: 0.75 an hour together
    assert listed(editor)["schedules"][0]["saved"] == 0  # nothing is claimed ahead of a look
    for hour in range(1, 12):
        run(NIGHT + timedelta(hours=hour))  # KubeiQ looks once an hour
    assert listed(editor)["schedules"][0]["saved"] == pytest.approx(11 * 0.75)
    run(MORNING)  # woken at 09:00, two hours after the last look: found at zero, so counted
    now = listed(editor)["schedules"][0]
    assert now["saved"] == pytest.approx(13 * 0.75)
    assert now["asleep_share"] == pytest.approx(1 - 50 / 168)


def test_time_kubeiq_did_not_look_is_not_claimed(editor: TestClient, shop: FakeCluster) -> None:
    """KubeiQ was down all night: it cannot know the namespace stayed at zero, so one look
    counts two hours at most."""
    made = scheduled(editor)
    run(NIGHT)
    priced_at(made["id"], 0.25)
    run(MORNING)
    assert listed(editor)["schedules"][0]["saved"] == pytest.approx(2 * 0.75)


def test_a_workload_found_running_saved_nothing(editor: TestClient, shop: FakeCluster) -> None:
    made = scheduled(editor)
    run(NIGHT)
    priced_at(made["id"], 0.25)
    web = f"{DEPLOYMENTS}/web"
    shop.objects[web]["spec"]["replicas"] = 2  # somebody started it by hand during the night
    shop.touch(web)
    run(NIGHT + timedelta(hours=1))
    assert listed(editor)["schedules"][0]["saved"] == pytest.approx(2 * 0.25)  # api and db
    run(NIGHT + timedelta(hours=2))
    run(NIGHT + timedelta(hours=2, minutes=30))  # half an hour later: not counted again
    assert listed(editor)["schedules"][0]["saved"] == pytest.approx(2 * 2 * 0.25)


def test_nothing_is_saved_on_paper_after_changes_were_forced_off(
    client: TestClient, editor: TestClient, shop: FakeCluster
) -> None:
    made = scheduled(editor)
    run(NIGHT)
    priced_at(made["id"], 0.25)
    run(NIGHT + timedelta(hours=1))

    def down(dry: bool) -> None:
        raise ApiException(status=503, reason="apiserver busy")

    shop.before = down
    forced = client.put("/api/v1/settings/changes", json={"enabled": False, "force": True})
    assert forced.status_code == 200 and forced.json()["held"]
    shop.before = None
    before = listed(editor)["schedules"][0]["saved"]
    for hour in range(2, 6):
        run(NIGHT + timedelta(hours=hour))
    assert listed(editor)["schedules"][0]["saved"] == before  # KubeiQ no longer looks or claims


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


# --- What KubeiQ scaled down is never lost (the record comes first) ----------------------------


def held_now(browser: TestClient) -> set[tuple[str, int]]:
    return {(h["name"], h["replicas"]) for h in listed(browser)["schedules"][0]["held"]}


def fail_writes_after(fake: FakeCluster, good: int) -> None:
    """The API server answers ``good`` writes, then 503 to every one after."""
    left = [good]

    def before(dry: bool) -> None:
        left[0] -= 1
        if left[0] < 0:
            raise ApiException(status=503, reason="apiserver busy")

    fake.before = before


def test_a_list_that_fails_before_anything_is_scaled(
    editor: TestClient, shop: FakeCluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reviewer's case: a 503 on the StatefulSet list in the first round."""
    scheduled(editor)
    import kubeiq.core.k8s as k8s

    real, calls = k8s.get_json, [0]

    def flaky(api: Any, path: str, *args: Any) -> dict[str, Any]:
        if path == STATEFULSETS:
            calls[0] += 1
            if calls[0] == 1:
                raise ApiException(status=503, reason="apiserver busy")
        return real(api, path, *args)

    monkeypatch.setattr("kubeiq.core.k8s.get_json", flaky)
    run(NIGHT)
    run(NIGHT + timedelta(minutes=1))
    assert held_now(editor) == {("web", 2), ("api", 1), ("db", 1)}
    run(MORNING)
    assert replicas(shop) == {"web": 2, "api": 1, "db": 1, "parked": 0, "synced": 3, "pinned": 1}


def test_a_sleep_cut_short_is_finished_by_the_next_round(
    editor: TestClient, shop: FakeCluster
) -> None:
    scheduled(editor)
    fail_writes_after(shop, 1)  # web goes down, then the API server stops answering
    run(NIGHT)
    assert replicas(shop)["web"] == 0 and replicas(shop)["api"] is None
    # Written down before it was touched: web, and api, whose patch nobody answered.
    assert held_now(editor) == {("web", 2), ("api", 1)}
    assert listed(editor)["schedules"][0]["state"] == "asleep"  # shown as asleep, not as awake
    shop.before = None
    run(NIGHT + timedelta(minutes=1))
    assert replicas(shop) == {"web": 0, "api": 0, "db": 0, "parked": 0, "synced": 3, "pinned": 1}
    assert held_now(editor) == {("web", 2), ("api", 1), ("db", 1)}
    run(MORNING)
    assert replicas(shop) == {"web": 2, "api": 1, "db": 1, "parked": 0, "synced": 3, "pinned": 1}


def test_a_sleep_cut_short_is_given_back_in_the_morning(
    editor: TestClient, shop: FakeCluster
) -> None:
    """The cluster stays unreachable all night. In the morning everything KubeiQ touched has
    its replicas back, from the record alone."""
    scheduled(editor)
    fail_writes_after(shop, 2)
    run(NIGHT)
    assert (replicas(shop)["web"], replicas(shop)["api"], replicas(shop)["db"]) == (0, 0, 1)
    shop.before = None
    run(MORNING)
    assert replicas(shop) == {"web": 2, "api": 1, "db": 1, "parked": 0, "synced": 3, "pinned": 1}
    now = listed(editor)["schedules"][0]
    assert now["state"] == "awake" and now["held"] == []


def test_the_note_on_a_workload_is_never_believed(editor: TestClient, shop: FakeCluster) -> None:
    """Anyone in the namespace can write ``kubeiq.io/sleep-replicas``. KubeiQ wakes from its own
    record: a forged note neither changes a count nor adopts a workload."""
    scheduled(editor)
    run(NIGHT)
    shop.objects[f"{DEPLOYMENTS}/web"]["metadata"]["annotations"][sleep.HELD] = "50"
    shop.touch(f"{DEPLOYMENTS}/web")
    shop.objects[f"{DEPLOYMENTS}/parked"]["metadata"]["annotations"] = {sleep.HELD: "50"}
    shop.touch(f"{DEPLOYMENTS}/parked")
    run(MORNING)
    assert replicas(shop)["web"] == 2 and replicas(shop)["parked"] == 0


def test_a_new_workload_of_the_same_name_is_not_the_one_that_slept(
    editor: TestClient, shop: FakeCluster
) -> None:
    scheduled(editor)
    run(NIGHT)
    # Deleted and made again overnight, at zero on purpose.
    again = workload("web", 0)
    again["metadata"].update(uid="uid-web-2", resourceVersion="900")
    shop.objects[f"{DEPLOYMENTS}/web"] = again
    run(MORNING)
    assert replicas(shop)["web"] == 0 and replicas(shop)["api"] == 1
    assert listed(editor)["schedules"][0]["state"] == "awake"


def test_kubeiqs_agent_stays_up_wherever_it_runs(editor: TestClient, shop: FakeCluster) -> None:
    agent = workload("kubeiq-agent", 1)
    agent["metadata"]["labels"] = {"app.kubernetes.io/name": "kubeiq-agent"}
    agent["metadata"]["resourceVersion"] = "100"
    shop.objects[f"{DEPLOYMENTS}/kubeiq-agent"] = agent
    scheduled(editor)
    preview = editor.post("/api/v1/cost/sleep/preview", json=OFFICE).json()
    assert "kubeiq-agent" in {s["name"] for s in preview["skipped"]}
    run(NIGHT)
    assert replicas(shop)["kubeiq-agent"] == 1 and replicas(shop)["web"] == 0
    skipped = {s["name"]: s["reason"] for s in listed(editor)["schedules"][0]["skipped"]}
    assert skipped["kubeiq-agent"] == "Part of KubeiQ, which has to stay up to wake the rest"


def test_kubeiqs_own_namespace_never_sleeps(
    editor: TestClient, shop: FakeCluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Asked for by a person, the one gate refuses KubeiQ's own namespace on the cluster it runs
    in (clusters/home.py). A schedule that was there before is left alone by the loop: Cluster
    Cost's own guard knows that namespace by name."""
    made = scheduled(editor)
    kubeiq_lives_in(monkeypatch, "shop")
    again = editor.post("/api/v1/cost/sleep", json={**OFFICE, "wake_at": "09:00"})
    assert again.status_code == 403 and again.json()["detail"] == home.REFUSAL
    woken = editor.post(f"/api/v1/cost/sleep/{made['id']}/wake", json={})
    assert woken.status_code == 403 and woken.json()["detail"] == home.REFUSAL
    run(NIGHT)
    assert replicas(shop)["web"] != 0 and shop.writes == 0
    home.forget()


def test_the_preview_says_what_would_be_scaled_down(
    client: TestClient, editor: TestClient, shop: FakeCluster
) -> None:
    """Shown for the person to confirm before the schedule is saved. Changes nothing."""
    far = (datetime.now(UTC).weekday() + 3) % 7
    body = {**OFFICE, "days": [far], "wake_at": "00:00", "sleep_at": "00:01"}
    got = editor.post("/api/v1/cost/sleep/preview", json=body)
    assert got.status_code == 200, got.text
    preview = got.json()
    assert preview["asleep_now"] and preview["next_change"]
    assert {(w["kind"], w["name"], w["replicas"]) for w in preview["workloads"]} == {
        ("Deployment", "web", 2),
        ("Deployment", "api", 1),
        ("StatefulSet", "db", 1),
    }
    assert {s["name"] for s in preview["skipped"]} == {"synced", "pinned"}
    assert shop.writes == 0 and listed(editor)["schedules"] == []
    other = editor.post("/api/v1/cost/sleep/preview", json={**body, "namespace": "other"})
    assert other.status_code == 403
    assert (
        client.post(
            "/api/v1/cost/sleep/preview", json={**body, "namespace": "kube-system"}
        ).status_code
        == 422
    )


def test_the_saving_is_what_the_sleeping_workloads_cost(
    editor: TestClient, shop: FakeCluster
) -> None:
    """Not the namespace's whole bill: its volumes and load balancer cost the same all night,
    and what was left running was not put to sleep."""
    made = scheduled(editor)
    run(NIGHT)

    async def read() -> tuple[float, float, list[dict[str, Any]]]:
        async with get_sessionmaker()() as session:
            row = await session.get(CostSleep, made["id"])
            assert row is not None
            priced = (await service.see(session, get_registry(), CLUSTER)).priced
            whole = sum(
                x.cost
                for x in [*priced.pods, *priced.claims, *priced.balancers]
                if x.namespace == "shop"
            )
            return row.hourly, whole, list(row.held)

    hourly, whole, held = asyncio.run(read())
    assert 0 < hourly < whole
    assert hourly == pytest.approx(sum(h["hourly"] for h in held))
    assert {h["name"] for h in held if h["hourly"] > 0} == {"web", "db"}  # api runs no pod


def test_two_copies_of_kubeiq_do_not_both_act(editor: TestClient, shop: FakeCluster) -> None:
    made = scheduled(editor)

    async def run_while_another_holds() -> None:
        assert await lease.take(f"sleep:{made['id']}", 60, "the-other-copy")
        await sleep.run_once(get_registry(), NIGHT)

    asyncio.run(run_while_another_holds())
    assert shop.writes == 0  # the other copy is on it
    asyncio.run(lease.give_back(f"sleep:{made['id']}", "the-other-copy"))
    run(NIGHT)
    assert replicas(shop)["web"] == 0


def test_people_are_told_about_the_first_night_and_a_namespace_that_will_not_wake(
    client: TestClient, editor: TestClient, shop: FakeCluster
) -> None:
    made = scheduled(editor)
    offered = {r["id"] for r in client.get("/api/v1/settings/notifications").json()["available"]}
    assert {"cost.sleep", "cost.revert", "cost.stuck"} <= offered
    # What needs a person is told without anyone setting it up; the routine news is not.
    on = client.get("/api/v1/settings/notifications").json()["rules"]["enabled"]
    assert "cost.stuck" in on and "cost.sleep" not in on and "cost.revert" not in on

    def keys() -> list[str]:
        async def read() -> list[str]:
            async with get_sessionmaker()() as session:
                found = await session.scalars(select(AlertOutbox.key))
                return sorted(k for k in found.all() if k.startswith("cost."))

        return asyncio.run(read())

    run(NIGHT)
    assert keys() == [f"cost.sleep:{made['id']}:first"]
    run(MORNING)
    run(NIGHT + timedelta(days=4))  # Monday night: not the first any more
    assert keys() == [f"cost.sleep:{made['id']}:first"]

    def webhook(dry: bool) -> None:
        raise refused(422, "quota exceeded")

    shop.before = webhook
    run(MORNING + timedelta(days=4))
    assert keys() == [f"cost.sleep:{made['id']}:first", f"cost.stuck:{made['id']}:stuck:2027-01-05"]


# --- Before KubeiQ stops making changes, it gives back what it holds ---------------------------


def test_turning_changes_off_wakes_what_sleeps_first(
    client: TestClient, editor: TestClient, shop: FakeCluster
) -> None:
    far = (datetime.now(UTC).weekday() + 3) % 7
    scheduled(editor, days=[far], wake_at="00:00", sleep_at="00:01")
    run(datetime.now(UTC))
    assert replicas(shop)["web"] == 0
    # The page asks first what KubeiQ holds, to show it in the confirmation.
    shown = client.get("/api/v1/settings/changes").json()
    assert shown["enabled"] and len(shown["held"]) == 1
    assert "shop is asleep" in shown["held"][0]["what"]
    assert "kubectl -n shop scale deployment/web --replicas=2" in shown["held"][0]["restore"]

    off = client.put("/api/v1/settings/changes", json={"enabled": False})
    assert off.status_code == 200 and off.json() == {"enabled": False, "force": False, "held": []}
    assert replicas(shop) == {"web": 2, "api": 1, "db": 1, "parked": 0, "synced": 3, "pinned": 1}
    writes = shop.writes
    run(datetime.now(UTC))  # off: KubeiQ writes nothing, the schedule waits
    assert shop.writes == writes and "turned off" in listed(editor)["schedules"][0]["paused"]


def test_the_switch_does_not_go_off_while_something_cannot_be_given_back(
    client: TestClient, editor: TestClient, shop: FakeCluster
) -> None:
    far = (datetime.now(UTC).weekday() + 3) % 7
    scheduled(editor, days=[far], wake_at="00:00", sleep_at="00:01")
    run(datetime.now(UTC))

    def down(dry: bool) -> None:
        raise ApiException(status=503, reason="apiserver busy")

    shop.before = down
    refused_off = client.put("/api/v1/settings/changes", json={"enabled": False})
    assert refused_off.status_code == 409
    assert "shop is asleep" in refused_off.json()["detail"]
    assert "Nothing was turned off" in refused_off.json()["detail"]
    assert client.get("/api/v1/settings/changes").json()["enabled"] is True

    # Said and confirmed: it goes off, and the way back by hand is on record.
    forced = client.put("/api/v1/settings/changes", json={"enabled": False, "force": True})
    assert forced.status_code == 200 and len(forced.json()["held"]) == 1
    log = client.get("/api/v1/audit").json()
    said = next(e for e in log if e["action"] == "settings.changes" and "off" in e["detail"])
    assert "kubectl -n shop scale deployment/web --replicas=2" in said["detail"]
    assert "kubectl -n shop scale statefulset/db --replicas=1" in said["detail"]


def test_the_loop_cannot_put_it_back_to_sleep_before_the_switch_is_off(
    client: TestClient, editor: TestClient, shop: FakeCluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The minute loop comes round after KubeiQ woke the namespace and before the switch is
    saved. The schedule is still on and due: without a hold it would sleep again, for good."""
    far = (datetime.now(UTC).weekday() + 3) % 7
    scheduled(editor, days=[far], wake_at="00:00", sleep_at="00:01")
    run(datetime.now(UTC))
    assert replicas(shop)["web"] == 0
    real = products.release

    async def release_then_tick(session: Any, cluster_ids: Any, by: str) -> Any:
        left = await real(session, cluster_ids, by)
        await sleep.run_once(get_registry(), datetime.now(UTC))  # the loop lands here
        return left

    monkeypatch.setattr(products, "release", release_then_tick)
    off = client.put("/api/v1/settings/changes", json={"enabled": False})
    assert off.status_code == 200 and off.json()["held"] == []
    assert replicas(shop)["web"] == 2 and replicas(shop)["db"] == 1
    run(datetime.now(UTC) + timedelta(hours=2))  # the hold has run out; the switch is off
    assert replicas(shop)["web"] == 2


def test_a_schedule_that_is_awake_and_due_is_held_too(
    client: TestClient, editor: TestClient, shop: FakeCluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing is asleep yet when the switch is turned off, and the hours end that very minute."""
    far = (datetime.now(UTC).weekday() + 3) % 7
    scheduled(editor, days=[far], wake_at="00:00", sleep_at="00:01")
    real = products.release

    async def release_then_tick(session: Any, cluster_ids: Any, by: str) -> Any:
        left = await real(session, cluster_ids, by)
        await sleep.run_once(get_registry(), datetime.now(UTC))
        return left

    monkeypatch.setattr(products, "release", release_then_tick)
    assert client.put("/api/v1/settings/changes", json={"enabled": False}).status_code == 200
    assert shop.writes == 0 and replicas(shop)["web"] == 2


def test_held_again_after_the_release_still_refuses(
    client: TestClient, editor: TestClient, shop: FakeCluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever acted in between: the switch is saved only when nothing is held at that moment."""

    async def release(session: Any, cluster_ids: Any, by: str) -> list[Any]:
        return []  # all given back, it says

    async def held(session: Any, cluster_ids: Any = None) -> list[Any]:
        return [products.Holding("cost", CLUSTER, "shop is asleep again", ["kubectl scale ..."])]

    monkeypatch.setattr(products, "release", release)
    monkeypatch.setattr(products, "held", held)
    refused_off = client.put("/api/v1/settings/changes", json={"enabled": False})
    assert refused_off.status_code == 409 and "asleep again" in refused_off.json()["detail"]
    monkeypatch.undo()
    assert client.get("/api/v1/settings/changes").json()["enabled"] is True


def test_a_long_piece_of_work_keeps_its_lease(client: TestClient) -> None:
    async def work() -> tuple[bool, bool]:
        async with lease.only("sleep:slow", seconds=0.3):
            await asyncio.sleep(0.5)  # longer than the lease: it was renewed meanwhile
            during = await lease.take("sleep:slow", 60, "another-copy")
        after = await lease.take("sleep:slow", 60, "another-copy")
        return during, after

    assert asyncio.run(work()) == (False, True)


def test_a_removed_cluster_leaves_the_way_to_wake_it_on_record(
    client: TestClient, editor: TestClient, shop: FakeCluster
) -> None:
    scheduled(editor)
    run(NIGHT)

    async def forget() -> None:
        async with get_sessionmaker()() as session:
            await service.forget_clusters(session, {CLUSTER})

    asyncio.run(forget())
    log = client.get("/api/v1/audit").json()
    last = next(e for e in log if e["action"] == sleep.WAKE and not e["ok"])
    assert "The cluster was removed while this namespace was asleep" in last["detail"]
    assert "kubectl -n shop scale deployment/web --replicas=2" in last["detail"]


def test_starting_without_cluster_cost_says_what_it_still_holds(
    editor: TestClient, shop: FakeCluster
) -> None:
    said: list[str] = []
    sink = logger.add(lambda message: said.append(str(message)), level="WARNING")

    async def start() -> None:
        async with get_sessionmaker()() as session:
            await hold.warn_when_off(session)

    try:
        asyncio.run(start())
        assert said == []  # nothing held: nothing to say
        scheduled(editor)
        run(NIGHT)
        asyncio.run(start())
    finally:
        logger.remove(sink)
    text = "".join(said)
    assert "Cluster Cost is turned off" in text and "KUBEIQ_PRODUCTS" in text
    assert "kubectl -n shop scale deployment/web --replicas=2" in text


def test_a_namespace_waits_for_an_automatic_fix_before_it_sleeps(
    editor: TestClient, shop: FakeCluster
) -> None:
    async def fixing(status: str) -> None:
        async with get_sessionmaker()() as session:
            found = await session.get(AutofixRun, "r1") or AutofixRun(
                id="r1",
                project_id="p",
                cluster_id=CLUSTER,
                namespace="shop",
                workload="Deployment/shop/web",
                kind="probe",
                problem="x",
                mode="auto",
            )
            found.status = status
            session.add(found)
            await session.commit()

    scheduled(editor)
    asyncio.run(fixing("applied"))
    run(NIGHT)
    assert shop.writes == 0 and listed(editor)["schedules"][0]["state"] == "awake"
    asyncio.run(fixing("fixed"))
    run(NIGHT + timedelta(minutes=1))
    assert listed(editor)["schedules"][0]["state"] == "asleep" and shop.writes > 0
