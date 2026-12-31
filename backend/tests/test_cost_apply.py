"""Cluster Cost: applying a right-sizing recommendation, the watch that takes it back, and the
savings ledger (ADR 0063)."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kubeiq.clusters.registry import get_registry
from kubeiq.db.models import CostChange
from kubeiq.db.session import get_sessionmaker
from kubeiq.fixes import live, plan
from kubeiq.products.cost import apply
from kubeiq.products.cost.rightsize import Amount, Recommendation
from tests.fake_cluster import FakeCluster, refused
from tests.fake_cost import Cluster
from tests.fake_cost import cost_cluster as cost_cluster
from tests.test_api_tokens import CLUSTER, member, sign_in

PATH = "/apis/apps/v1/namespaces/shop/deployments/web"
PODS = "/api/v1/namespaces/shop/pods"
WEB = {"cluster_id": CLUSTER, "namespace": "shop", "kind": "Deployment", "name": "web"}
SINCE = datetime(2026, 12, 31, 12, tzinfo=UTC)


def deployment(cpu: str = "500m", memory: str = "1Gi", ready: int = 2) -> dict[str, Any]:
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "web", "namespace": "shop", "uid": "uid-web", "generation": 1},
        "spec": {
            "replicas": 2,
            "selector": {"matchLabels": {"app": "web"}},
            "template": {
                "spec": {
                    "containers": [
                        {
                            "name": "app",
                            "image": "nginx:1.27",
                            "resources": {"requests": {"cpu": cpu, "memory": memory}},
                        }
                    ]
                }
            },
        },
        "status": {"replicas": 2, "readyReplicas": ready},
    }


def new_pod(name: str = "web-new", at: datetime | None = None, **status: Any) -> dict[str, Any]:
    created = (at or SINCE + timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
    return {"metadata": {"name": name, "creationTimestamp": created}, "status": status}


@pytest.fixture
def workload(monkeypatch: pytest.MonkeyPatch, cost_cluster: Cluster) -> FakeCluster:
    fake = FakeCluster((PATH, deployment()))
    monkeypatch.setattr(live, "request", fake.request)
    cost_cluster.serve(PODS, [])
    return fake


@pytest.fixture
def editor(client: TestClient) -> TestClient:
    member(client, "ed", ["shop"], role="editor")
    client.put("/api/v1/settings/changes", json={"enabled": True})
    return sign_in(client, "ed", "ed-password")


def reader_of(client: TestClient) -> TestClient:
    """A second member of the project, who may only read."""
    body = {"username": "ro", "password": "ro-password"}
    user_id = client.post("/api/v1/users", json=body).json()["id"]
    project = client.get("/api/v1/projects").json()[0]
    members = [
        *({"user_id": m["user_id"], "role": m["role"]} for m in project["members"]),
        {"user_id": user_id, "role": "viewer"},
    ]
    saved = client.put(
        f"/api/v1/projects/{project['id']}",
        json={"name": project["name"], "scopes": project["scopes"], "members": members},
    )
    assert saved.status_code == 200, saved.text
    return sign_in(client, "ro", "ro-password")


def requests_of(fake: FakeCluster) -> dict[str, str]:
    container = fake.objects[PATH]["spec"]["template"]["spec"]["containers"][0]
    return dict(container["resources"]["requests"])


def watch(now: datetime | None = None) -> None:
    asyncio.run(apply.watch_once(get_registry(), now))


def reviewed(browser: TestClient) -> dict[str, Any]:
    got = browser.post("/api/v1/cost/rightsizing/review", json=WEB)
    assert got.status_code == 200, got.text
    return dict(got.json())


def applied(browser: TestClient, **body: Any) -> dict[str, Any]:
    review = reviewed(browser)
    got = browser.post(f"/api/v1/cost/changes/{review['id']}/apply", json=body)
    assert got.status_code == 200, got.text
    return dict(got.json())


# --- Planning ----------------------------------------------------------------------------------


def rec(**amounts: Amount) -> Recommendation:
    none = Amount(request=None, limit=None, recommended=None)
    return Recommendation(
        id="shop/Deployment/web/app",
        namespace="shop",
        kind="Deployment",
        name="web",
        container="app",
        pods=2,
        cpu=amounts.get("cpu", none),
        memory=amounts.get("memory", none),
        hours=200,
        samples=2400,
        since=None,
        source="x",
        confidence="high",
        direction="lower",
        monthly=10,
        notes=[],
        needs_restart=False,
        applicable=True,
    )


def test_the_edits_are_the_recommendation_on_the_live_object() -> None:
    cpu = Amount(request=0.5, limit=None, recommended=0.12)
    mem = Amount(request=2**30, limit=None, recommended=352 * 2**20, recommended_limit=512 * 2**20)
    edits = apply.edits_for(deployment(), [rec(cpu=cpu, memory=mem)])
    base = ["spec", "template", "spec", "containers", "name=app", "resources"]
    assert [(e.at, e.before, e.after) for e in edits] == [
        ([*base, "requests", "cpu"], "500m", "120m"),
        ([*base, "requests", "memory"], "1Gi", "352Mi"),
        ([*base, "limits", "memory"], None, "512Mi"),
    ]
    assert [(x.field, x.before, x.after) for x in apply.lines_of(edits)] == [
        ("CPU request", "500m", "120m"),
        ("Memory request", "1Gi", "352Mi"),
        ("Memory limit", None, "512Mi"),
    ]


def test_a_workload_that_changed_is_not_planned() -> None:
    cpu = Amount(request=0.5, limit=None, recommended=0.12)
    with pytest.raises(plan.PlanError) as stale:
        apply.edits_for(deployment(cpu="250m"), [rec(cpu=cpu)])
    assert stale.value.stale
    gone = deployment()
    gone["spec"]["template"]["spec"]["containers"][0]["name"] = "other"
    with pytest.raises(plan.PlanError):
        apply.edits_for(gone, [rec(cpu=cpu)])
    with pytest.raises(plan.PlanError):
        apply.edits_for(deployment(), [rec()])  # nothing to change
    # The same amount written another way is the same.
    assert apply.edits_for(deployment(cpu="0.5"), [rec(cpu=cpu)])[0].before == "0.5"


# --- The watch ---------------------------------------------------------------------------------


def test_an_out_of_memory_kill_always_counts() -> None:
    killed = {"lastState": {"terminated": {"reason": "OOMKilled"}}, "restartCount": 1}
    pods = [new_pod(containerStatuses=[killed])]
    now = SINCE + timedelta(minutes=10)
    assert apply.regression(pods, SINCE, True, now) == (
        "web-new was killed for running out of memory"
    )
    assert apply.regression(pods, SINCE, False, now) is not None
    # A pod of the old template says nothing about the change.
    old = [new_pod(at=SINCE - timedelta(hours=1), containerStatuses=[killed])]
    assert apply.regression(old, SINCE, True, now) is None


def test_restarts_and_pending_pods_count_only_if_it_was_healthy_before() -> None:
    now = SINCE + timedelta(minutes=10)
    looping = [new_pod(containerStatuses=[{"restartCount": 4, "state": {"running": {}}}])]
    assert apply.regression(looping, SINCE, True, now) == "web-new keeps restarting (4 times)"
    assert apply.regression(looping, SINCE, False, now) is None
    backoff = [{"restartCount": 1, "state": {"waiting": {"reason": "CrashLoopBackOff"}}}]
    assert apply.regression([new_pod(containerStatuses=backoff)], SINCE, True, now)
    stuck = new_pod(
        phase="Pending", conditions=[{"type": "PodScheduled", "reason": "Unschedulable"}]
    )
    assert apply.regression([stuck], SINCE, True, now) == "web-new does not fit on any node"
    assert apply.regression([stuck], SINCE, True, SINCE + timedelta(minutes=3)) is None  # too soon
    fine = [new_pod(phase="Running", containerStatuses=[{"restartCount": 0}])]
    assert apply.regression(fine, SINCE, True, now) is None


# --- Over the API ------------------------------------------------------------------------------


def test_a_review_changes_nothing_and_shows_everything(
    editor: TestClient, workload: FakeCluster
) -> None:
    review = reviewed(editor)
    assert workload.writes == 0 and requests_of(workload) == {"cpu": "500m", "memory": "1Gi"}
    assert [(x["field"], x["before"], x["after"]) for x in review["lines"]] == [
        ("CPU request", "500m", "120m"),
        ("Memory request", "1Gi", "352Mi"),
    ]
    assert "cpu: 500m" in review["before"] and "cpu: 120m" in review["after"]
    assert review["monthly"] > 0 and review["confirm_name"] is None
    assert review["warnings"][0].startswith("Its pods are replaced")
    assert review["summary"].startswith("Right-size web: app cpu request 500m to 120m")
    left = datetime.fromisoformat(review["expires_at"]) - datetime.now(UTC)
    assert timedelta(minutes=9) < left <= timedelta(minutes=10)


def test_apply_makes_exactly_the_reviewed_change(
    client: TestClient, editor: TestClient, workload: FakeCluster
) -> None:
    done = applied(editor)
    assert requests_of(workload) == {"cpu": "120m", "memory": "352Mi"} and workload.writes == 1
    assert done["status"] == "applied" and done["can_undo"] and done["username"] == "ed"
    watching = datetime.fromisoformat(done["watch_until"]) - datetime.fromisoformat(
        done["applied_at"]
    )
    assert watching == timedelta(minutes=60)
    events = [e for e in client.get("/api/v1/audit").json() if e["action"] == "cost.rightsize"]
    assert len(events) == 1 and events[0]["ok"] and events[0]["target"] == "deployments/web"
    assert events[0]["namespace"] == "shop" and "500m to 120m" in events[0]["detail"]
    # A review is used once.
    again = editor.post(f"/api/v1/cost/changes/{done['id']}/apply", json={})
    assert again.status_code == 409 and workload.writes == 1


def test_changes_pass_the_one_gate(
    client: TestClient, editor: TestClient, workload: FakeCluster
) -> None:
    review = reviewed(editor)
    # Someone who may only read.
    reader = reader_of(client)
    assert reader.post("/api/v1/cost/rightsizing/review", json=WEB).status_code == 403
    assert reader.post(f"/api/v1/cost/changes/{review['id']}/apply", json={}).status_code == 403
    # Another namespace than the editor's project.
    lab = {**WEB, "namespace": "lab", "name": "x"}
    assert editor.post("/api/v1/cost/rightsizing/review", json=lab).status_code == 403
    # The switch is off.
    client.put("/api/v1/settings/changes", json={"enabled": False})
    assert editor.post(f"/api/v1/cost/changes/{review['id']}/apply", json={}).status_code == 403
    assert editor.post("/api/v1/cost/rightsizing/review", json=WEB).status_code == 403
    assert workload.writes == 0
    refusals = [e for e in client.get("/api/v1/audit").json() if e["action"] == "cost.rightsize"]
    assert len(refusals) >= 4 and not any(e["ok"] for e in refusals)


def test_a_production_cluster_asks_for_its_name(
    client: TestClient, editor: TestClient, workload: FakeCluster
) -> None:
    client.put(
        "/api/v1/settings/clusters/meta",
        json={"cluster_id": CLUSTER, "labels": [{"name": "production", "color": "red"}]},
    )
    review = reviewed(editor)
    name = review["confirm_name"]
    assert name
    url = f"/api/v1/cost/changes/{review['id']}/apply"
    assert editor.post(url, json={}).status_code == 422 and workload.writes == 0
    assert editor.post(url, json={"confirm": name}).status_code == 200 and workload.writes == 1


def test_a_workload_that_changed_after_the_review_is_not_overwritten(
    editor: TestClient, workload: FakeCluster
) -> None:
    review = reviewed(editor)
    workload.touch(PATH)
    got = editor.post(f"/api/v1/cost/changes/{review['id']}/apply", json={})
    assert got.status_code == 409 and "changed after your review" in got.json()["detail"]
    assert requests_of(workload) == {"cpu": "500m", "memory": "1Gi"}


def test_what_the_cluster_refuses_is_said_and_recorded(
    client: TestClient, editor: TestClient, workload: FakeCluster
) -> None:
    def quota(dry: bool) -> None:
        raise refused(403, 'admission webhook "policy.example" denied the request: too small')

    workload.before = quota
    got = editor.post("/api/v1/cost/rightsizing/review", json=WEB)
    assert (
        got.status_code == 422
        and "An admission policy in the cluster refused" in (got.json()["detail"])
    )
    assert workload.writes == 0


def test_the_watch_takes_a_bad_change_back(
    client: TestClient, editor: TestClient, workload: FakeCluster, cost_cluster: Cluster
) -> None:
    done = applied(editor)
    watch()
    assert requests_of(workload)["cpu"] == "120m"  # nothing wrong: left alone
    killed = {"state": {"terminated": {"reason": "OOMKilled"}}, "restartCount": 1}
    cost_cluster.serve(PODS, [new_pod(at=datetime.now(UTC), containerStatuses=[killed])])
    watch()
    assert requests_of(workload) == {"cpu": "500m", "memory": "1Gi"}
    ledger = editor.get("/api/v1/cost/ledger", params={"cluster_id": CLUSTER}).json()
    (line,) = ledger["entries"]
    assert line["id"] == done["id"] and line["status"] == "reverted" and not line["can_undo"]
    assert line["ended_by"] == "KubeiQ" and "killed for running out of memory" in line["reason"]
    assert ledger["in_effect_monthly"] == 0
    reverts = [
        e for e in client.get("/api/v1/audit").json() if e["action"] == "cost.rightsize.revert"
    ]
    assert len(reverts) == 1 and reverts[0]["username"] == "KubeiQ" and reverts[0]["ok"]
    watch()  # and it is not looked at again
    assert workload.writes == 2


def test_taking_back_gets_through_a_rollout(
    editor: TestClient,
    workload: FakeCluster,
    cost_cluster: Cluster,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Found on a real cluster: during a rollout the Deployment's own controller writes its
    status all the time, so the version read a moment ago is already old."""
    done = applied(editor)
    monkeypatch.setattr(apply, "BACK_PAUSE", 0)
    busy = 3

    def controller(dry: bool) -> None:
        nonlocal busy
        if busy:
            busy -= 1
            workload.touch(PATH)

    workload.before = controller
    undone = editor.post(f"/api/v1/cost/changes/{done['id']}/undo", json={})
    assert undone.status_code == 200 and undone.json()["status"] == "undone"
    assert requests_of(workload) == {"cpu": "500m", "memory": "1Gi"}

    # A controller that never stops: nothing is taken back, and it can be tried again.
    done = applied(editor)
    workload.before = lambda dry: workload.touch(PATH)
    stuck = editor.post(f"/api/v1/cost/changes/{done['id']}/undo", json={})
    assert stuck.status_code == 409 and "Try again" in stuck.json()["detail"]
    assert requests_of(workload)["cpu"] == "120m"
    ledger = editor.get("/api/v1/cost/ledger", params={"cluster_id": CLUSTER}).json()
    assert ledger["entries"][0]["status"] == "applied" and ledger["entries"][0]["can_undo"]
    # The watch leaves it for its next round too, and gets through once the rollout is over.
    killed = {"state": {"terminated": {"reason": "OOMKilled"}}, "restartCount": 1}
    cost_cluster.serve(PODS, [new_pod(at=datetime.now(UTC), containerStatuses=[killed])])
    watch()
    assert requests_of(workload)["cpu"] == "120m"
    workload.before = None
    watch()
    assert requests_of(workload) == {"cpu": "500m", "memory": "1Gi"}


def test_a_change_that_holds_is_kept_and_counted(editor: TestClient, workload: FakeCluster) -> None:
    done = applied(editor, watch_minutes=30)
    watch(datetime.now(UTC) + timedelta(minutes=29))
    params = {"cluster_id": CLUSTER}
    assert editor.get("/api/v1/cost/ledger", params=params).json()["entries"][0]["status"] == (
        "applied"
    )
    watch(datetime.now(UTC) + timedelta(minutes=31))
    ledger = editor.get("/api/v1/cost/ledger", params=params).json()
    assert ledger["entries"][0]["status"] == "kept" and ledger["entries"][0]["can_undo"]
    assert ledger["in_effect_monthly"] == pytest.approx(done["monthly"]) and done["monthly"] > 0

    async def age() -> None:  # as if it had been applied a month ago
        async with get_sessionmaker()() as session:
            row = await session.get(CostChange, done["id"])
            assert row is not None
            row.applied_at = datetime.now(UTC) - timedelta(hours=730)
            await session.commit()

    asyncio.run(age())
    ledger = editor.get("/api/v1/cost/ledger", params=params).json()
    assert ledger["saved"] == pytest.approx(done["monthly"], rel=0.01)


def test_someone_elses_change_is_left_alone(editor: TestClient, workload: FakeCluster) -> None:
    done = applied(editor)
    container = workload.objects[PATH]["spec"]["template"]["spec"]["containers"][0]
    container["resources"]["requests"]["cpu"] = "300m"  # GitOps, or a person
    workload.touch(PATH)
    watch()
    ledger = editor.get("/api/v1/cost/ledger", params={"cluster_id": CLUSTER}).json()
    assert ledger["entries"][0]["status"] == "changed" and requests_of(workload)["cpu"] == "300m"
    undo = editor.post(f"/api/v1/cost/changes/{done['id']}/undo", json={})
    assert undo.status_code == 409 and workload.writes == 1


def test_a_person_can_take_a_change_back(
    client: TestClient, editor: TestClient, workload: FakeCluster
) -> None:
    done = applied(editor)
    reader = reader_of(client)
    assert reader.post(f"/api/v1/cost/changes/{done['id']}/undo", json={}).status_code == 403
    undone = editor.post(f"/api/v1/cost/changes/{done['id']}/undo", json={})
    assert undone.status_code == 200 and undone.json()["status"] == "undone"
    assert undone.json()["ended_by"] == "ed" and not undone.json()["can_undo"]
    assert requests_of(workload) == {"cpu": "500m", "memory": "1Gi"}
    assert editor.post(f"/api/v1/cost/changes/{done['id']}/undo", json={}).status_code == 409
    assert editor.post("/api/v1/cost/changes/nope/undo", json={}).status_code == 404


def test_a_deleted_workload_ends_the_watch(editor: TestClient, workload: FakeCluster) -> None:
    applied(editor)
    del workload.objects[PATH]
    watch()
    ledger = editor.get("/api/v1/cost/ledger", params={"cluster_id": CLUSTER}).json()
    assert ledger["entries"][0]["status"] == "gone"


def test_the_ledger_shows_a_reader_their_namespaces(
    client: TestClient, editor: TestClient, workload: FakeCluster
) -> None:
    applied(editor)
    member(client, "lab", ["lab"])
    other = sign_in(client, "lab", "lab-password")
    assert other.get("/api/v1/cost/ledger", params={"cluster_id": CLUSTER}).json()["entries"] == []
    assert len(client.get("/api/v1/cost/ledger", params={"cluster_id": CLUSTER}).json()["entries"])
