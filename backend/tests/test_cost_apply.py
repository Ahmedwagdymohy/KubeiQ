"""Cluster Cost: applying a right-sizing recommendation, the watch that takes it back, and the
savings ledger (ADR 0063)."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from kubernetes.client.exceptions import ApiException
from sqlalchemy import select

from kubeiq.clusters import home
from kubeiq.clusters.registry import get_registry
from kubeiq.db.models import AlertOutbox, AutofixRun, CostChange, CostUsage
from kubeiq.db.session import get_sessionmaker
from kubeiq.fixes import live, plan
from kubeiq.products.cost import apply, lease, service, usage
from kubeiq.products.cost.rightsize import MIN_APPLY_HOURS, Amount, Recommendation
from tests.conftest import kubeiq_lives_in
from tests.fake_cluster import FakeCluster, refused
from tests.fake_cost import Cluster
from tests.fake_cost import cost_cluster as cost_cluster
from tests.test_api_tokens import CLUSTER, member, sign_in

PATH = "/apis/apps/v1/namespaces/shop/deployments/web"
PODS = "/api/v1/namespaces/shop/pods"
SETS = "/apis/apps/v1/namespaces/shop/replicasets"
REVISION = "deployment.kubernetes.io/revision"
WEB = {"cluster_id": CLUSTER, "namespace": "shop", "kind": "Deployment", "name": "web"}
SINCE = datetime(2026, 12, 31, 12, tzinfo=UTC)


def deployment(cpu: str = "500m", memory: str = "1Gi", ready: int = 2) -> dict[str, Any]:
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": "web",
            "namespace": "shop",
            "uid": "uid-web",
            "generation": 1,
            "annotations": {REVISION: "2"},
        },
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
        "status": {"replicas": 2, "readyReplicas": ready, "updatedReplicas": 2},
    }


def replica_set(name: str, revision: str, owner: str = "uid-web") -> dict[str, Any]:
    return {
        "metadata": {
            "name": name,
            "uid": f"uid-{name}",
            "annotations": {REVISION: revision},
            "ownerReferences": [{"kind": "Deployment", "uid": owner}],
        }
    }


def new_pod(
    name: str = "web-new",
    at: datetime | None = None,
    owner: str | None = "uid-web-new",
    **status: Any,
) -> dict[str, Any]:
    """A pod of the rollout the change made: owned by the ReplicaSet of the present revision."""
    created = (at or SINCE + timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
    meta: dict[str, Any] = {"name": name, "creationTimestamp": created}
    if owner:
        meta["ownerReferences"] = [{"kind": "ReplicaSet", "uid": owner}]
    return {"metadata": meta, "status": status}


def measure(hours: int, name: str = "web", container: str = "app") -> None:
    """``hours`` of history of web, at what its pods use now."""

    async def write() -> None:
        key = ("shop", "Deployment", name, container)
        start = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
        async with get_sessionmaker()() as session:
            for back in range(1, hours + 1):
                session.add(
                    CostUsage(
                        cluster_id=CLUSTER,
                        series=usage.series_id(key),
                        namespace=key[0],
                        kind=key[1],
                        name=key[2],
                        container=key[3],
                        hour=start - timedelta(hours=back),
                        samples=12,
                        cpu_sum=12 * 0.11,
                        cpu_max=0.12,
                        memory_sum=12 * 278 * 2**20,
                        memory_max=300 * 2**20,
                    )
                )
            await session.commit()

    asyncio.run(write())


@pytest.fixture
def workload(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, cost_cluster: Cluster
) -> FakeCluster:
    fake = FakeCluster((PATH, deployment()))
    monkeypatch.setattr(live, "request", fake.request)
    cost_cluster.serve(PODS, [])
    cost_cluster.serve(SETS, [replica_set("web-old", "1"), replica_set("web-new", "2")])
    measure(MIN_APPLY_HOURS + 6)  # more than the day KubeiQ wants before it changes anything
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
        apply.edits_for(gone, [rec(cpu=cpu)])  # nothing of it is in the template
    with pytest.raises(plan.PlanError):
        apply.edits_for(deployment(), [rec()])  # nothing to change
    # The same amount written another way is the same.
    assert apply.edits_for(deployment(cpu="0.5"), [rec(cpu=cpu)])[0].before == "0.5"


# --- The watch ---------------------------------------------------------------------------------


def test_an_out_of_memory_kill_counts_when_memory_was_lowered() -> None:
    killed = {"lastState": {"terminated": {"reason": "OOMKilled"}}, "restartCount": 1}
    pods = [new_pod(containerStatuses=[killed])]
    now = SINCE + timedelta(minutes=10)
    assert apply.regression(pods, SINCE, True, now) == (
        "web-new was killed for running out of memory"
    )
    assert apply.regression(pods, SINCE, False, now) is not None
    # The change gave it more memory: it cannot be why the pod ran out, and taking it back
    # would only make things worse.
    raised = apply.Effect(memory_lowered=False, lowered=False, raised=True)
    assert apply.regression(pods, SINCE, True, now, raised) is None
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
    # Only what the change could cause: lower values make no pod too big for a node, and
    # higher ones make none crash.
    only_lower = apply.Effect(memory_lowered=True, lowered=True, raised=False)
    only_higher = apply.Effect(memory_lowered=False, lowered=False, raised=True)
    assert apply.regression([stuck], SINCE, True, now, only_lower) is None
    assert apply.regression(looping, SINCE, True, now, only_higher) is None


def test_what_a_change_could_cause() -> None:
    base = ["spec", "template", "spec", "containers", "name=app", "resources"]

    def edit(section: str, resource: str, before: str | None, after: str) -> plan.Edit:
        return plan.Edit(at=[*base, section, resource], before=before, after=after)

    lower = apply.effect_of([edit("requests", "memory", "1Gi", "352Mi")])
    assert lower == apply.Effect(memory_lowered=True, lowered=True, raised=False)
    higher = apply.effect_of([edit("requests", "memory", "256Mi", "1Gi")])
    assert higher == apply.Effect(memory_lowered=False, lowered=False, raised=True)
    cpu = apply.effect_of([edit("requests", "cpu", "500m", "120m")])
    assert cpu == apply.Effect(memory_lowered=False, lowered=True, raised=False)
    # A limit where there was none holds the container tighter than before.
    capped = apply.effect_of([edit("limits", "memory", None, "512Mi")])
    assert capped == apply.Effect(memory_lowered=True, lowered=True, raised=False)
    asked = apply.effect_of([edit("requests", "cpu", None, "100m")])
    assert asked == apply.Effect(memory_lowered=False, lowered=False, raised=True)


def test_a_sidecar_a_webhook_adds_is_not_in_the_template() -> None:
    """istio-proxy runs in every pod and in no template. Its recommendation is dropped; the
    app's is still planned."""
    cpu = Amount(request=0.5, limit=None, recommended=0.12)
    proxy = rec(cpu=Amount(request=0.1, limit=None, recommended=0.02))
    proxy = proxy.model_copy(update={"container": "istio-proxy"})
    app = rec(cpu=cpu)
    edits = apply.edits_for(deployment(), [proxy, app])
    assert [e.at[4] for e in edits] == ["name=app"]
    # The ledger claims what was written, not what was recommended for the sidecar too.
    proxy, app = proxy.model_copy(update={"monthly": 7.0}), app.model_copy(update={"monthly": 5.0})
    assert apply.saving([proxy, app], edits) == 5.0


def test_a_limit_without_a_request_is_what_the_pod_runs_with() -> None:
    """Kubernetes gives such a pod its limit as the request. The recommendation saw that; the
    template holds no request, and the plan adds one."""
    obj = deployment()
    obj["spec"]["template"]["spec"]["containers"][0]["resources"] = {"limits": {"cpu": "500m"}}
    cpu = Amount(request=0.5, limit=0.5, recommended=0.12)
    (edit,) = apply.edits_for(obj, [rec(cpu=cpu)])
    assert (edit.at[-2:], edit.before, edit.after) == (["requests", "cpu"], None, "120m")
    with pytest.raises(plan.PlanError) as stale:  # the limit changed: not what was seen
        apply.edits_for(obj, [rec(cpu=Amount(request=1.0, limit=1.0, recommended=0.12))])
    assert stale.value.stale


def test_the_time_of_a_change_is_the_clusters_own() -> None:
    """Pods carry the cluster's clock. KubeiQ's may be minutes off, and then every old pod
    would look new, or every new one old."""
    obj = deployment()
    obj["metadata"]["managedFields"] = [
        {"manager": "kubectl", "time": "2026-12-31T13:00:00Z"},
        {"manager": live.FIX_MANAGER, "time": "2026-12-31T11:58:30Z"},
    ]
    row = CostChange(status="applying")
    apply._landed(row, obj, SINCE)
    assert row.status == "applied"
    assert row.applied_at == datetime(2026, 12, 31, 11, 58, 30, tzinfo=UTC)
    assert row.template_hash == apply.template_hash(obj) and row.accrued_at == SINCE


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
    assert abs(watching - timedelta(minutes=60)) < timedelta(seconds=5)
    events = [e for e in client.get("/api/v1/audit").json() if e["action"] == "cost.rightsize"]
    # On record before it is sent, and again when the cluster took it.
    assert len(events) == 2 and all(e["ok"] and e["target"] == "deployments/web" for e in events)
    assert sorted(e["detail"].startswith("Sending: ") for e in events) == [False, True]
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


def test_kubeiqs_own_namespace_is_never_resized(
    client: TestClient,
    editor: TestClient,
    workload: FakeCluster,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On the cluster KubeiQ runs in, the one gate refuses its namespace (clusters/home.py):
    the review, the apply of a review made earlier, and taking a change back."""
    review = reviewed(editor)
    done = applied(editor)
    kubeiq_lives_in(monkeypatch, "shop")
    for path, body in (
        ("/api/v1/cost/rightsizing/review", WEB),
        (f"/api/v1/cost/changes/{review['id']}/apply", {}),
        (f"/api/v1/cost/changes/{done['id']}/undo", {}),
    ):
        answer = editor.post(path, json=body)
        assert answer.status_code == 403 and answer.json()["detail"] == home.REFUSAL, path
    assert workload.writes == 1  # the change made before, and nothing since
    home.forget()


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


def saved(browser: TestClient) -> float:
    ledger = browser.get("/api/v1/cost/ledger", params={"cluster_id": CLUSTER}).json()
    return float(ledger["saved"])


def test_a_change_that_holds_is_kept(
    client: TestClient, editor: TestClient, workload: FakeCluster
) -> None:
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
    # Every state a change moves to is in the activity log.
    kept = [e for e in client.get("/api/v1/audit").json() if e["action"] == apply.WATCH]
    assert len(kept) == 1 and "The watch ended with nothing wrong" in kept[0]["detail"]
    # The API holds the watch to the half hour the decision record promises.
    short = editor.post(f"/api/v1/cost/changes/{done['id']}/apply", json={"watch_minutes": 10})
    assert short.status_code == 422


def test_a_saving_is_counted_only_while_kubeiq_sees_it(
    client: TestClient, editor: TestClient, workload: FakeCluster
) -> None:
    """The ledger under-claims. An hour counts when KubeiQ looked, the values were still in
    place and the workload ran with them."""
    done = applied(editor, watch_minutes=30)
    start = datetime.now(UTC)
    an_hour = done["monthly"] / 730
    assert saved(editor) == 0  # nothing seen yet: nothing claimed
    watch(start + timedelta(hours=1, minutes=1))
    assert saved(editor) == pytest.approx(an_hour, rel=0.05)
    watch(start + timedelta(hours=1, minutes=30))  # looked at once an hour
    assert saved(editor) == pytest.approx(an_hour, rel=0.05)

    # Asleep, or scaled to zero by anyone: it runs nothing, so it saves nothing. Sleep
    # schedules count that time themselves, and it is not counted twice.
    workload.objects[PATH]["spec"]["replicas"] = 0
    workload.touch(PATH)
    watch(start + timedelta(hours=2, minutes=5))
    assert saved(editor) == pytest.approx(an_hour, rel=0.05)
    workload.objects[PATH]["spec"]["replicas"] = 2
    # A paused Deployment keeps its old pods: the new values reached none.
    workload.objects[PATH]["spec"]["paused"] = True
    workload.touch(PATH)
    watch(start + timedelta(hours=3, minutes=10))
    assert saved(editor) == pytest.approx(an_hour, rel=0.05)
    del workload.objects[PATH]["spec"]["paused"]
    # Half of the rollout done: half of the saving.
    workload.objects[PATH]["status"]["updatedReplicas"] = 1
    workload.touch(PATH)
    watch(start + timedelta(hours=4, minutes=12))
    assert saved(editor) == pytest.approx(1.5 * an_hour, rel=0.05)
    workload.objects[PATH]["status"]["updatedReplicas"] = 2

    # KubeiQ was off for a day. Nobody looked, so two hours of it are counted and no more.
    watch(start + timedelta(hours=30))
    assert saved(editor) == pytest.approx(3.5 * an_hour, rel=0.05)

    # GitOps put the old values back: the saving stops, and the ledger says so.
    container = workload.objects[PATH]["spec"]["template"]["spec"]["containers"][0]
    container["resources"]["requests"] = {"cpu": "500m", "memory": "1Gi"}
    workload.touch(PATH)
    watch(start + timedelta(hours=32))
    ledger = editor.get("/api/v1/cost/ledger", params={"cluster_id": CLUSTER}).json()
    (line,) = ledger["entries"]
    assert line["status"] == "changed" and "no longer counted" in line["reason"]
    assert ledger["in_effect_monthly"] == 0
    assert ledger["saved"] == pytest.approx(3.5 * an_hour, rel=0.05)
    watch(start + timedelta(hours=40))
    assert saved(editor) == pytest.approx(3.5 * an_hour, rel=0.05)
    moves = [e["detail"] for e in client.get("/api/v1/audit").json() if e["action"] == apply.WATCH]
    assert any("no longer counted" in d for d in moves)


def test_amounts_in_two_currencies_are_never_added_up(
    client: TestClient, editor: TestClient, workload: FakeCluster
) -> None:
    done = applied(editor, watch_minutes=30)
    watch(datetime.now(UTC) + timedelta(hours=1, minutes=1))
    before = saved(editor)
    assert before > 0
    sheet = client.get("/api/v1/cost/prices").json()["sheet"]
    client.put("/api/v1/cost/prices", json={**sheet, "currency": "EUR", "usd_rate": 0.9})
    ledger = editor.get("/api/v1/cost/ledger", params={"cluster_id": CLUSTER}).json()
    # The entry is listed with its own currency, and is in neither total.
    assert ledger["currency"] == "EUR" and ledger["other_currencies"] == ["USD"]
    assert ledger["saved"] == 0 and ledger["in_effect_monthly"] == 0
    assert ledger["entries"][0]["currency"] == "USD" and ledger["entries"][0]["id"] == done["id"]
    assert ledger["entries"][0]["saved"] == pytest.approx(before)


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


# --- Written down before it is sent ------------------------------------------------------------


def status_of(browser: TestClient) -> dict[str, Any]:
    ledger = browser.get("/api/v1/cost/ledger", params={"cluster_id": CLUSTER}).json()
    return dict(ledger["entries"][0])


def unanswered(dry: bool) -> None:
    if not dry:
        raise ApiException(status=504, reason="Gateway Timeout")


def test_a_change_nobody_answered_is_watched_and_settled(
    client: TestClient, editor: TestClient, workload: FakeCluster, cost_cluster: Cluster
) -> None:
    """The patch went through and its answer was lost. The change is in the cluster: it has to
    be in the ledger, in the activity log, and under watch."""
    review = reviewed(editor)
    workload.after = unanswered
    got = editor.post(f"/api/v1/cost/changes/{review['id']}/apply", json={})
    assert got.status_code == 502 and "keeps checking" in got.json()["detail"]
    assert requests_of(workload)["cpu"] == "120m"  # it did arrive
    assert status_of(editor)["status"] == "applying"
    log = [e for e in client.get("/api/v1/audit").json() if e["action"] == "cost.rightsize"]
    assert any(e["detail"].startswith("Sending: ") for e in log)
    assert any(e["detail"].startswith("No answer") and not e["ok"] for e in log)

    workload.after = None
    watch()
    line = status_of(editor)
    assert line["status"] == "applied" and line["can_undo"]
    moves = [e["detail"] for e in client.get("/api/v1/audit").json() if e["action"] == apply.WATCH]
    assert any("It went through" in d for d in moves)
    # And it is watched like any other: a regression takes it back.
    killed = {"state": {"terminated": {"reason": "OOMKilled"}}, "restartCount": 1}
    cost_cluster.serve(PODS, [new_pod(at=datetime.now(UTC), containerStatuses=[killed])])
    watch()
    assert status_of(editor)["status"] == "reverted" and requests_of(workload)["cpu"] == "500m"


def test_a_change_that_never_arrived_is_dropped(editor: TestClient, workload: FakeCluster) -> None:
    review = reviewed(editor)
    workload.before = unanswered
    got = editor.post(f"/api/v1/cost/changes/{review['id']}/apply", json={})
    assert got.status_code == 502 and requests_of(workload)["cpu"] == "500m"
    workload.before = None
    watch()  # the request may still be on its way
    assert status_of(editor)["status"] == "applying"
    watch(datetime.now(UTC) + timedelta(minutes=3))
    line = status_of(editor)
    assert line["status"] == "dropped" and "never took this change" in line["reason"]
    assert not line["can_undo"] and requests_of(workload)["cpu"] == "500m"


# --- Whose pods, and whose fault ---------------------------------------------------------------

KILLED = {"state": {"terminated": {"reason": "OOMKilled"}}, "restartCount": 1}


def test_another_workloads_pods_with_the_same_labels_prove_nothing(
    editor: TestClient, workload: FakeCluster, cost_cluster: Cluster
) -> None:
    applied(editor)
    now = datetime.now(UTC)
    cost_cluster.serve(
        PODS,
        [
            # A Job that copies web's labels, a pod nobody owns, and a pod of the ReplicaSet
            # before this rollout.
            new_pod("job-1", now, owner="uid-some-job", containerStatuses=[KILLED]),
            new_pod("bare", now, owner=None, containerStatuses=[KILLED]),
            new_pod("web-old-1", now, owner="uid-web-old", containerStatuses=[KILLED]),
        ],
    )
    watch()
    assert requests_of(workload)["cpu"] == "120m" and status_of(editor)["status"] == "applied"


def test_a_selector_without_labels_still_finds_its_pods(
    editor: TestClient, workload: FakeCluster, cost_cluster: Cluster
) -> None:
    """matchExpressions only: there is no label to ask for. The pods are found by their owner."""
    expressions = [{"key": "app", "operator": "In", "values": ["web"]}]
    workload.objects[PATH]["spec"]["selector"] = {"matchExpressions": expressions}
    applied(editor)
    cost_cluster.serve(PODS, [new_pod(at=datetime.now(UTC), containerStatuses=[KILLED])])
    watch()
    assert requests_of(workload) == {"cpu": "500m", "memory": "1Gi"}
    assert status_of(editor)["status"] == "reverted"


def test_a_rollout_by_someone_else_is_not_blamed_on_the_change(
    client: TestClient, editor: TestClient, workload: FakeCluster, cost_cluster: Cluster
) -> None:
    """CI ships a new image during the watch and it crash-loops. The values KubeiQ set are
    still there and are not why: the watch ends, and nothing is taken back."""
    applied(editor)
    workload.objects[PATH]["spec"]["template"]["spec"]["containers"][0]["image"] = "nginx:broken"
    workload.objects[PATH]["metadata"]["annotations"][REVISION] = "3"
    workload.touch(PATH)
    cost_cluster.serve(SETS, [replica_set("web-new", "2"), replica_set("web-ci", "3")])
    looping = [{"restartCount": 7, "state": {"waiting": {"reason": "CrashLoopBackOff"}}}]
    cost_cluster.serve(
        PODS, [new_pod("web-ci-1", datetime.now(UTC), "uid-web-ci", containerStatuses=looping)]
    )
    watch()
    line = status_of(editor)
    assert line["status"] == "kept" and "Another rollout" in line["reason"]
    assert requests_of(workload)["cpu"] == "120m" and workload.writes == 1
    moves = [e["detail"] for e in client.get("/api/v1/audit").json() if e["action"] == apply.WATCH]
    assert any("Another rollout" in d for d in moves)


# --- What KubeiQ will not resize ---------------------------------------------------------------


def test_too_little_measured_is_not_applied(
    client: TestClient, editor: TestClient, monkeypatch: pytest.MonkeyPatch, cost_cluster: Cluster
) -> None:
    fake = FakeCluster((PATH, deployment()))
    monkeypatch.setattr(live, "request", fake.request)
    measure(5)
    got = editor.post("/api/v1/cost/rightsizing/review", json=WEB)
    assert got.status_code == 422
    assert "measured this workload for 5 of the 24 hours" in got.json()["detail"]
    listed = editor.get("/api/v1/cost/rightsizing", params={"cluster_id": CLUSTER}).json()
    web = next(r for r in listed["recommendations"] if r["name"] == "web")
    assert web["applicable"] and "5 of the 24 hours" in web["blocked"]
    assert fake.calls == []  # not even read


def test_a_workload_whose_pods_would_keep_the_old_values_is_refused(
    editor: TestClient, workload: FakeCluster
) -> None:
    workload.objects[PATH]["spec"]["paused"] = True
    got = editor.post("/api/v1/cost/rightsizing/review", json=WEB)
    assert got.status_code == 422 and "paused" in got.json()["detail"]
    assert apply._no_rollout("StatefulSet", {"spec": {"updateStrategy": {"type": "OnDelete"}}})
    assert apply._no_rollout("DaemonSet", {"spec": {"updateStrategy": {"type": "OnDelete"}}})
    assert apply._no_rollout("StatefulSet", {"spec": {}}) is None


def test_kubeiq_does_not_resize_itself(editor: TestClient, workload: FakeCluster) -> None:
    workload.objects[PATH]["metadata"]["labels"] = {"app.kubernetes.io/name": "kubeiq-agent"}
    got = editor.post("/api/v1/cost/rightsizing/review", json=WEB)
    assert got.status_code == 422 and "part of KubeiQ" in got.json()["detail"]


# --- With cluster changes off, KubeiQ writes nothing -------------------------------------------


def outbox() -> list[str]:
    async def read() -> list[str]:
        async with get_sessionmaker()() as session:
            found = await session.scalars(select(AlertOutbox.key))
            return sorted(k for k in found.all() if k.startswith("cost."))

    return asyncio.run(read())


def test_a_revert_is_told(editor: TestClient, workload: FakeCluster, cost_cluster: Cluster) -> None:
    done = applied(editor)
    cost_cluster.serve(PODS, [new_pod(at=datetime.now(UTC), containerStatuses=[KILLED])])
    watch()
    assert status_of(editor)["status"] == "reverted"
    assert outbox() == [f"cost.revert:{done['id']}:reverted"]


def test_turning_changes_off_settles_what_is_watched(
    client: TestClient, editor: TestClient, workload: FakeCluster, cost_cluster: Cluster
) -> None:
    """One last look, which takes back what got worse; then the watch ends and says why."""
    applied(editor)
    shown = client.get("/api/v1/settings/changes").json()
    assert "right-sizing change of shop/web is still watched" in shown["held"][0]["what"]
    assert shown["held"][0]["restore"] == [
        "kubectl -n shop set resources deployment/web -c app --requests=cpu=500m,memory=1Gi"
    ]
    off = client.put("/api/v1/settings/changes", json={"enabled": False})
    assert off.status_code == 200 and off.json()["held"] == []
    line = status_of(editor)
    assert line["status"] == "kept" and "the watch ended early" in line["reason"]
    assert requests_of(workload)["cpu"] == "120m"

    # A second one, which got worse: taken back as part of turning the switch off.
    client.put("/api/v1/settings/changes", json={"enabled": True})
    container = workload.objects[PATH]["spec"]["template"]["spec"]["containers"][0]
    container["resources"]["requests"] = {"cpu": "500m", "memory": "1Gi"}
    workload.touch(PATH)
    applied(editor)
    cost_cluster.serve(PODS, [new_pod(at=datetime.now(UTC), containerStatuses=[KILLED])])
    assert client.put("/api/v1/settings/changes", json={"enabled": False}).status_code == 200
    assert status_of(editor)["status"] == "reverted"
    assert requests_of(workload) == {"cpu": "500m", "memory": "1Gi"}


def test_a_removed_cluster_leaves_the_way_to_undo_a_watched_change_on_record(
    client: TestClient, editor: TestClient, workload: FakeCluster, cost_cluster: Cluster
) -> None:
    """Removed anyway, while KubeiQ could not settle the change: the record goes, so the way to
    put the old values back by hand is written down first."""
    applied(editor)

    async def forget() -> None:
        async with get_sessionmaker()() as session:
            await service.forget_clusters(session, {CLUSTER})
            await session.commit()

    asyncio.run(forget())
    log = client.get("/api/v1/audit").json()
    last = next(e for e in log if e["action"] == apply.WATCH and not e["ok"])
    assert "The cluster was removed while this change was still watched" in last["detail"]
    assert "kubectl -n shop set resources deployment/web -c app" in last["detail"]


def test_with_changes_off_a_regression_goes_to_a_person(
    client: TestClient, editor: TestClient, workload: FakeCluster, cost_cluster: Cluster
) -> None:
    """The switch went off while the cluster could not be reached, and the admin went on.
    After that KubeiQ writes nothing: it says what it saw and how to put it back by hand."""
    done = applied(editor)
    workload.before = unanswered
    real = live.get

    def down(*_: Any) -> dict[str, Any]:
        raise ApiException(status=503, reason="apiserver busy")

    live.get = down  # type: ignore[assignment]
    try:
        refused_off = client.put("/api/v1/settings/changes", json={"enabled": False})
        assert refused_off.status_code == 409 and "still watched" in refused_off.json()["detail"]
        forced = client.put("/api/v1/settings/changes", json={"enabled": False, "force": True})
        assert forced.status_code == 200
    finally:
        live.get = real  # type: ignore[assignment]
    workload.before = None
    cost_cluster.serve(PODS, [new_pod(at=datetime.now(UTC), containerStatuses=[KILLED])])
    writes = workload.writes
    watch()
    line = status_of(editor)
    assert workload.writes == writes and requests_of(workload)["cpu"] == "120m"
    assert line["status"] == "failed" and "Cluster changes are turned off" in line["reason"]
    assert outbox() == [f"cost.stuck:{done['id']}:failed"]  # on by default: it needs a person
    failed = [
        e for e in client.get("/api/v1/audit").json() if e["action"] == "cost.rightsize.revert"
    ]
    assert len(failed) == 1 and not failed[0]["ok"]


def test_two_copies_of_kubeiq_do_not_both_settle_a_change(
    editor: TestClient, workload: FakeCluster, cost_cluster: Cluster
) -> None:
    done = applied(editor)
    cost_cluster.serve(PODS, [new_pod(at=datetime.now(UTC), containerStatuses=[KILLED])])

    async def while_another_holds() -> None:
        assert await lease.take(f"change:{done['id']}", 60, "the-other-copy")
        await apply.watch_once(get_registry())

    asyncio.run(while_another_holds())
    assert status_of(editor)["status"] == "applied" and workload.writes == 1
    busy = editor.post(f"/api/v1/cost/changes/{done['id']}/undo", json={})
    assert busy.status_code == 409 and "Try again" in busy.json()["detail"]
    asyncio.run(lease.give_back(f"change:{done['id']}", "the-other-copy"))
    watch()
    assert status_of(editor)["status"] == "reverted"


def test_a_workload_an_automatic_fix_is_checking_is_left_alone(
    editor: TestClient, workload: FakeCluster
) -> None:
    async def fixing(status: str) -> None:
        async with get_sessionmaker()() as session:
            row = await session.get(AutofixRun, "r1") or AutofixRun(
                id="r1",
                project_id="p",
                cluster_id=WEB["cluster_id"],
                namespace="shop",
                workload="Deployment/shop/web",
                kind="resource",
                problem="x",
                mode="auto",
            )
            row.status = status
            session.add(row)
            await session.commit()

    review = reviewed(editor)
    path = f"/api/v1/cost/changes/{review['id']}/apply"
    for status in ("running", "applied"):
        asyncio.run(fixing(status))
        got = editor.post(path, json={})
        assert got.status_code == 409 and "automatic fix" in got.json()["detail"]
    assert workload.writes == 0
    asyncio.run(fixing("fixed"))  # the same review still works
    assert editor.post(path, json={}).status_code == 200 and workload.writes == 1
