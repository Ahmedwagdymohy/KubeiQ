"""Automatic fixes (ADR 0070): off unless three switches are on, rules only, checked, put back
when they did not work, limited, and recorded."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from kubeiq.agent.diagnosis import Diagnosis, DiagnosisReport
from kubeiq.auth import plan
from kubeiq.autofix import blast, delivery, engine, policy
from kubeiq.clusters import home
from kubeiq.clusters.registry import get_registry
from kubeiq.db.models import (
    AlertOutbox,
    AuditEvent,
    AutofixRun,
    CostChange,
    CostSleep,
    Fix,
    Investigation,
)
from kubeiq.db.session import get_sessionmaker
from kubeiq.detectors.changes import (
    Change,
    SetEnv,
    SetImage,
    SetIngressBackend,
    SetProbePort,
    SetResource,
    SetScaleTarget,
    SetSelector,
    Target,
)
from kubeiq.detectors.models import Severity
from kubeiq.fixes import live
from tests.conftest import kubeiq_lives_in
from tests.fake_cluster import FakeCluster
from tests.test_api_tokens import CLUSTER, member, new_token, sign_in, with_token
from tests.test_fixes import IMAGE, PATH, REF, in_db
from tests.test_fixes import deployment as plain_deployment

PRODUCTION = [{"name": "production", "color": "red"}]
WEB = Target(kind="Deployment", namespace="shop", name="web")
# The fix most tests make: the readiness probe asks port 8081, the container listens on 80.
PROBE = SetProbePort(
    target=WEB,
    container="app",
    probe="readiness",
    handler="httpGet",
    was=8081,
    port=80,
    refused=True,
)
MEMORY = SetResource(
    target=WEB, container="app", section="limits", resource="memory", was="64Mi", value="256Mi"
)
POD = "Pod/shop/web-5d9c7-x1"
PODS = "/api/v1/namespaces/shop/pods"
SETS = "/apis/apps/v1/namespaces/shop/replicasets"


def deployment(**meta: Any) -> dict[str, Any]:
    obj = plain_deployment(**meta)
    container = obj["spec"]["template"]["spec"]["containers"][0]
    container["readinessProbe"] = {"httpGet": {"path": "/", "port": 8081}}
    container["resources"] = {"limits": {"memory": "64Mi"}}
    return obj


def owned_pods(*extra: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """What the cluster says about who owns the pods: web's ReplicaSet, and its one pod."""
    rs = {
        "metadata": {
            "name": "web-5d9c7",
            "uid": "rs1",
            "ownerReferences": [{"kind": "Deployment", "uid": "u1", "controller": True}],
        }
    }
    pod = {
        "metadata": {
            "name": "web-5d9c7-x1",
            "uid": "p1",
            "ownerReferences": [
                {"kind": "ReplicaSet", "name": "web-5d9c7", "uid": "rs1", "controller": True}
            ],
        }
    }
    # Each is read by its name. The namespace is never listed: it may hold thousands.
    return [
        *((f"{PODS}/{p['metadata']['name']}", p) for p in (pod, *extra)),
        (f"{SETS}/web-5d9c7", rs),
    ]


def port(cluster: FakeCluster) -> int:
    container = cluster.objects[PATH]["spec"]["template"]["spec"]["containers"][0]
    return int(container["readinessProbe"]["httpGet"]["port"])


def memory(cluster: FakeCluster) -> str:
    container = cluster.objects[PATH]["spec"]["template"]["spec"]["containers"][0]
    return str(container["resources"]["limits"]["memory"])


def report(change: Change | None = PROBE, source: str = "rules", **more: Any) -> DiagnosisReport:
    more.setdefault("affected", [REF, POD])  # as a real scan names them
    diagnosis = Diagnosis(
        incident_id=REF,
        title="web: Unhealthy",
        workload=REF,
        severity=Severity.CRITICAL,
        root_cause="the probe asks a port nothing listens on",
        explanation="...",
        confidence=92,
        source=source,  # type: ignore[arg-type]
        change=change,
        problem="ProbeFailure",
        **more,
    )
    return DiagnosisReport(
        cluster_id=CLUSTER, namespace=None, healthy=False, diagnoses=[diagnosis], duration_seconds=0
    )


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> FakeCluster:
    fake = FakeCluster((PATH, deployment()), *owned_pods())
    monkeypatch.setattr(live, "request", fake.request)
    return fake


@pytest.fixture
def verdicts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What the rules say after each fix, in order; "fixed" once the list is empty."""
    coming: list[str] = []

    async def check(fix_id: str, _registry: Any) -> None:
        verdict = coming.pop(0) if coming else "fixed"
        async with engine.get_sessionmaker()() as session:
            await session.execute(update(Fix).where(Fix.id == fix_id).values(verdict=verdict))
            await session.commit()

    async def scan(_api: Any, scope: Any, *_: Any, **__: Any) -> DiagnosisReport:
        return report().model_copy(update={"namespace": scope.namespace})

    monkeypatch.setattr(engine.checker, "run", check)
    monkeypatch.setattr(engine, "diagnose", scan)
    return coming


def allow(client: TestClient, mode: str = "auto", production: bool = False) -> str:
    """The three switches: changes, automatic fixes, and two kinds in the one project."""
    member(client, "ed", ["shop"], role="editor")
    assert client.put("/api/v1/settings/changes", json={"enabled": True}).status_code == 200
    assert client.put("/api/v1/autofix", json={"enabled": True}).status_code == 200
    project = client.get("/api/v1/projects").json()[0]["id"]
    saved = client.put(
        f"/api/v1/autofix/projects/{project}",
        json=[
            {"kind": "probe_port", "mode": mode, "production": production},
            {"kind": "resource", "mode": mode, "production": production},
        ],
    )
    assert saved.status_code == 200, saved.text
    return str(project)


def consider(found: DiagnosisReport | None = None, now: datetime | None = None) -> list[str]:
    return asyncio.run(engine.consider(get_registry(), found or report(), now))


def run_all(ids: list[str]) -> None:
    for run_id in ids:
        asyncio.run(engine.execute(get_registry(), run_id))


def runs() -> list[AutofixRun]:
    async def rows(session: Any) -> list[AutofixRun]:
        found = await session.scalars(select(AutofixRun).order_by(AutofixRun.created_at))
        return list(found)

    return in_db(rows)


def recorded(action: str = "autofix") -> list[tuple[str, bool, str]]:
    async def rows(session: Any) -> list[tuple[str, bool, str]]:
        found = await session.scalars(
            select(AuditEvent).where(AuditEvent.action == action).order_by(AuditEvent.id)
        )
        return [(e.username, e.ok, e.detail or "") for e in found]

    return in_db(rows)


def announced() -> list[str]:
    async def rows(session: Any) -> list[str]:
        found = await session.scalars(select(AlertOutbox).order_by(AlertOutbox.created_at))
        return [row.alert["title"] for row in found if row.alert["rule"] == "autofix.acted"]

    return in_db(rows)


def test_nothing_runs_until_all_three_switches_are_on(
    client: TestClient, cluster: FakeCluster, verdicts: list[str]
) -> None:
    member(client, "ed", ["shop"], role="editor")
    project = client.get("/api/v1/projects").json()[0]["id"]
    kinds = [{"kind": "probe_port", "mode": "auto"}]
    assert client.get("/api/v1/autofix").json()["enabled"] is False
    client.put(f"/api/v1/autofix/projects/{project}", json=kinds)
    assert consider() == []  # the kind is allowed, automatic fixes are off
    client.put("/api/v1/autofix", json={"enabled": True})
    assert consider() == []  # cluster changes are off (ADR 0009)
    client.put("/api/v1/settings/changes", json={"enabled": True})
    client.put(f"/api/v1/autofix/projects/{project}", json=[])
    assert consider() == []  # no kind is allowed in the project
    assert runs() == [] and cluster.writes == 0
    client.put(f"/api/v1/autofix/projects/{project}", json=kinds)
    assert len(consider()) == 1


def test_a_fix_that_works_is_kept_recorded_and_announced(
    client: TestClient, cluster: FakeCluster, verdicts: list[str]
) -> None:
    allow(client)
    run_all(consider())
    (run,) = runs()
    assert run.status == "fixed" and port(cluster) == 80
    assert run.investigation_id and run.fix_id

    async def proof(session: Any) -> tuple[str | None, str, str]:
        investigation = await session.get(Investigation, run.investigation_id)
        fix = await session.get(Fix, run.fix_id)
        return investigation.origin, fix.username, fix.status

    assert in_db(proof) == (f"autofix:{run.id}", "kubeiq-autofix", "applied")
    log = recorded()
    assert [who for who, _, _ in log] == ["kubeiq-autofix"] * 2
    assert log[0][2].startswith("Applied a fix: Point the readiness probe") and log[1][
        2
    ].startswith("Fixed")
    assert [(who, ok) for who, ok, _ in recorded("k8s.fix")] == [("kubeiq-autofix", True)]
    assert len(announced()) == 2
    assert client.get("/api/v1/autofix").json()["counts"]["fixed"] == 1


@pytest.mark.parametrize("verdict", ["failing", "other", "unknown"])
def test_a_fix_that_is_not_proven_is_put_back(
    client: TestClient, cluster: FakeCluster, verdicts: list[str], verdict: str
) -> None:
    allow(client)
    verdicts.append(verdict)
    run_all(consider())
    (run,) = runs()
    assert run.status == "reverted" and "previous values are back" in (run.detail or "")
    assert port(cluster) == 8081 and cluster.writes == 2
    assert [ok for _, ok, _ in recorded("k8s.fix.undo")] == [True]


def test_kubeiqs_own_namespace_is_never_fixed_on_its_own(
    client: TestClient, cluster: FakeCluster, verdicts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """On the cluster KubeiQ runs in, its own namespace holds its keys (clusters/home.py): the
    one gate refuses the automatic fix like anybody's."""
    allow(client)
    kubeiq_lives_in(monkeypatch, "shop")
    run_all(consider())
    (run,) = runs()
    assert run.status == "refused" and run.detail == home.REFUSAL
    assert port(cluster) == 8081 and cluster.writes == 0
    assert [(who, ok) for who, ok, _ in recorded("k8s.fix")] == [("kubeiq-autofix", False)]
    home.forget()


def test_a_fix_is_not_put_back_into_kubeiqs_own_namespace(
    client: TestClient, cluster: FakeCluster, verdicts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The undo is a change like the fix: where the namespace became KubeiQ's home after the
    fix, nothing is written and the run says loudly that a person has to look."""
    allow(client)
    verdicts.append("failing")
    check = engine.checker.run

    async def moved_in(fix_id: str, registry: Any) -> None:
        await check(fix_id, registry)
        kubeiq_lives_in(monkeypatch, "shop")

    monkeypatch.setattr(engine.checker, "run", moved_in)
    run_all(consider())
    (run,) = runs()
    assert run.status == "stuck" and home.REFUSAL in (run.detail or "")
    assert port(cluster) == 80 and cluster.writes == 1  # the fix, and no second write
    assert [ok for _, ok, _ in recorded("k8s.fix.undo")] == [False]
    home.forget()


def test_a_problem_gets_one_try_a_day(
    client: TestClient, cluster: FakeCluster, verdicts: list[str]
) -> None:
    allow(client)
    verdicts.append("failing")
    run_all(consider())
    assert consider() == [] and len(runs()) == 1  # never retries its own fix
    later = datetime.now(UTC) + timedelta(hours=25)
    assert len(consider(now=later)) == 1


def test_what_a_model_said_or_what_needs_a_value_never_runs(
    client: TestClient, cluster: FakeCluster, verdicts: list[str]
) -> None:
    allow(client)
    web = Target(kind="Deployment", namespace="shop", name="web")
    asks = SetImage(target=web, container="app", was="nginx:bad", image=None, suggested="1.27")
    env = SetEnv(target=web, container="app", name="DATABASE_URL")
    for found in (report(source="ai"), report(asks), report(env), report(None)):
        assert consider(found) == []
    assert runs() == [] and cluster.writes == 0


def test_the_problem_is_looked_at_again_before_anything_changes(
    client: TestClient,
    cluster: FakeCluster,
    verdicts: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    allow(client)

    async def healthy(_api: Any, scope: Any, *_: Any, **__: Any) -> DiagnosisReport:
        return DiagnosisReport(
            cluster_id=CLUSTER, namespace=scope.namespace, healthy=True, duration_seconds=0
        )

    monkeypatch.setattr(engine, "diagnose", healthy)
    run_all(consider())
    assert runs()[0].status == "gone" and cluster.writes == 0


def test_ask_first_waits_for_an_editor(
    client: TestClient,
    cluster: FakeCluster,
    verdicts: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    allow(client, mode="approval")
    assert consider() == [] and cluster.writes == 0
    editor = sign_in(client, "ed", "ed-password")
    (waiting,) = editor.get("/api/v1/autofix/runs", params={"status": "pending"}).json()
    assert waiting["can_decide"] is True and waiting["summary"].startswith(
        "Point the readiness probe"
    )
    url = f"/api/v1/autofix/runs/{waiting['id']}/decision"

    program = with_token(client, new_token(editor)["token"])
    assert program.post(url, json={"approve": True}).status_code == 403  # tokens only read
    assert editor.get("/api/v1/autofix").status_code == 403  # the switches are for admins

    monkeypatch.setattr(engine.runner, "start", lambda _registry, _ids: None)
    done = editor.post(url, json={"approve": True})
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "running" and done.json()["decided_by"] == "ed"
    assert editor.post(url, json={"approve": True}).status_code == 409  # once
    run_all([waiting["id"]])
    assert runs()[0].status == "fixed" and port(cluster) == 80
    assert recorded("autofix.approve") == [("ed", True, f"Approved: {waiting['summary']}")]
    assert "Approved by ed" in recorded()[-1][2]


def test_a_viewer_cannot_answer_and_a_rejection_changes_nothing(
    client: TestClient, cluster: FakeCluster, verdicts: list[str]
) -> None:
    allow(client, mode="approval")
    consider()
    run_id = runs()[0].id
    url = f"/api/v1/autofix/runs/{run_id}/decision"
    member(client, "vi", ["shop"], role="viewer")
    viewer = sign_in(client, "vi", "vi-password")
    (seen,) = viewer.get("/api/v1/autofix/runs", params={"status": "pending"}).json()
    assert seen["can_decide"] is False
    assert viewer.post(url, json={"approve": True}).status_code == 403
    assert recorded("autofix.approve")[0][:2] == ("vi", False)  # the attempt is on record
    assert client.post(url, json={"approve": False}).status_code == 200
    assert runs()[0].status == "rejected" and cluster.writes == 0
    assert client.post(url, json={"approve": True}).status_code == 409


def test_a_request_expires_and_turning_it_off_rejects_what_waits(
    client: TestClient, cluster: FakeCluster, verdicts: list[str]
) -> None:
    allow(client, mode="approval")
    consider()
    old = datetime.now(UTC) - timedelta(minutes=61)

    async def age(session: Any) -> None:
        await session.execute(update(AutofixRun).values(created_at=old))

    in_db(age)
    assert client.get("/api/v1/autofix/runs", params={"status": "pending"}).json() == []
    assert runs()[0].status == "expired"

    consider(now=datetime.now(UTC) + timedelta(hours=25))
    assert client.put("/api/v1/autofix", json={"enabled": False}).status_code == 200
    assert [r.status for r in runs()] == ["expired", "rejected"] and cluster.writes == 0


def test_production_needs_its_own_switch(
    client: TestClient, cluster: FakeCluster, verdicts: list[str]
) -> None:
    project = allow(client)
    client.put("/api/v1/settings/clusters/meta", json={"cluster_id": CLUSTER, "labels": PRODUCTION})
    assert consider() == []
    (run,) = runs()
    assert run.status == "refused" and "production" in (run.detail or "")
    assert cluster.writes == 0 and recorded()[0][1] is False

    client.put(
        f"/api/v1/autofix/projects/{project}",
        json=[{"kind": "probe_port", "mode": "auto", "production": True}],
    )
    run_all(consider(now=datetime.now(UTC) + timedelta(hours=25)))
    assert runs()[-1].status == "fixed" and port(cluster) == 80


def test_an_object_that_gitops_manages_is_left_alone(
    client: TestClient, verdicts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    owned = deployment(
        annotations={"argocd.argoproj.io/tracking-id": "shop:apps/Deployment:shop/web"}
    )
    fake = FakeCluster((PATH, owned), *owned_pods())
    monkeypatch.setattr(live, "request", fake.request)
    allow(client)
    proposed: list[str] = []

    async def open_pull_request(run: AutofixRun, diagnosis: Diagnosis) -> str:
        proposed.append(f"{run.workload}:{diagnosis.change.type if diagnosis.change else ''}")
        return "Opened pull request #12"

    monkeypatch.setattr(delivery, "_proposer", open_pull_request)
    run_all(consider())
    (run,) = runs()
    assert run.status == "refused" and fake.writes == 0
    assert "Argo CD manages this object" in (run.detail or "")
    assert "Opened pull request #12" in (run.detail or "")
    assert proposed == [f"{REF}:probe_port"]


def test_the_hourly_limit_and_the_environment_stop_it(
    client: TestClient,
    cluster: FakeCluster,
    verdicts: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    allow(client)
    limits = {"enabled": True, "per_cluster_per_hour": 1, "per_hour": 1}
    assert client.put("/api/v1/autofix", json=limits).status_code == 200
    run_all(consider())
    other = report().diagnoses[0].model_copy(update={"problem": "Other"})
    again = report().model_copy(update={"diagnoses": [other]})
    assert consider(again) == [] and len(runs()) == 1  # waits, and leaves no run behind

    monkeypatch.setenv("KUBEIQ_AUTOFIX", "false")
    engine.get_settings.cache_clear()
    later = datetime.now(UTC) + timedelta(hours=2)
    assert consider(again, later) == []
    assert client.get("/api/v1/autofix").json()["allowed"] is False
    assert client.put("/api/v1/autofix", json={"enabled": True}).status_code == 409


def test_two_fixes_put_back_pause_the_project(
    client: TestClient, cluster: FakeCluster, verdicts: list[str]
) -> None:
    project = allow(client)
    verdicts.extend(["failing", "failing"])
    run_all(consider())
    run_all(consider(now=datetime.now(UTC) + timedelta(hours=25)))

    async def today(session: Any) -> None:  # both within a day
        await session.execute(update(AutofixRun).values(finished_at=datetime.now(UTC)))

    in_db(today)
    in_db(lambda session: policy.pause(session, project, "2 automatic fixes were put back"))
    assert consider(now=datetime.now(UTC) + timedelta(hours=50)) == []
    state = client.get("/api/v1/autofix").json()
    assert state["projects"][0]["paused"] and state["counts"]["reverted"] == 2
    assert client.post(f"/api/v1/autofix/projects/{project}/resume").status_code == 200
    assert len(consider(now=datetime.now(UTC) + timedelta(hours=50))) == 1


def test_the_second_fix_put_back_pauses_by_itself(
    client: TestClient,
    cluster: FakeCluster,
    verdicts: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    allow(client)
    verdicts.extend(["failing", "failing"])
    run_all(consider())
    other = report().diagnoses[0].model_copy(update={"problem": "Other"})
    monkey = report().model_copy(update={"diagnoses": [other]})

    async def scan(_api: Any, scope: Any, *_: Any, **__: Any) -> DiagnosisReport:
        return monkey.model_copy(update={"namespace": scope.namespace})

    monkeypatch.setattr(engine, "diagnose", scan)
    run_all(consider(monkey))
    assert [r.status for r in runs()] == ["reverted", "reverted"]
    assert client.get("/api/v1/autofix").json()["projects"][0]["paused"]
    assert "paused for this project" in recorded()[-1][2]


def test_a_fix_that_cannot_be_put_back_is_said_loudly(
    client: TestClient,
    cluster: FakeCluster,
    verdicts: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    allow(client)
    verdicts.append("failing")

    async def check(fix_id: str, _registry: Any) -> None:
        # Someone changed the port again before KubeiQ could put it back.
        spec = cluster.objects[PATH]["spec"]["template"]["spec"]
        spec["containers"][0]["readinessProbe"]["httpGet"]["port"] = 9090
        async with engine.get_sessionmaker()() as session:
            await session.execute(update(Fix).where(Fix.id == fix_id).values(verdict="failing"))
            await session.commit()

    monkeypatch.setattr(engine.checker, "run", check)
    run_all(consider())
    (run,) = runs()
    assert run.status == "stuck" and "could not be put back" in (run.detail or "")
    assert port(cluster) == 9090
    assert client.get("/api/v1/autofix").json()["projects"][0]["paused"]


def test_after_a_restart_an_unchecked_fix_is_put_back(
    client: TestClient,
    cluster: FakeCluster,
    verdicts: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    allow(client)

    async def restart(_fix_id: str, _registry: Any) -> None:
        raise asyncio.CancelledError  # KubeiQ stops while the rules are checking

    monkeypatch.setattr(engine.checker, "run", restart)
    (run_id,) = consider()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(engine.execute(get_registry(), run_id))
    assert runs()[0].status == "applied" and port(cluster) == 80

    async def unknown(fix_id: str, _registry: Any) -> None:
        async with engine.get_sessionmaker()() as session:
            await session.execute(update(Fix).where(Fix.id == fix_id).values(verdict="unknown"))
            await session.commit()

    monkeypatch.setattr(engine.checker, "run", unknown)
    asyncio.run(engine.resume(get_registry(), stale=timedelta(0)))
    assert runs()[0].status == "reverted" and port(cluster) == 8081


def test_the_account_of_a_fix_reaches_one_namespace() -> None:
    who = engine.actor(CLUSTER, "shop")
    assert who.access.can("fix", CLUSTER, "shop")
    assert not who.access.can("fix", CLUSTER, "payments")
    assert not who.access.can("fix", CLUSTER, None)
    assert not who.access.can("delete", CLUSTER, "shop")
    assert not who.access.can("exec", CLUSTER, "shop") and not who.is_admin


# --- Blast radius ------------------------------------------------------------------------------


def nothing(_kind: str, _name: str | None, _selector: dict[str, str] | None) -> list[Any]:
    return []


def test_workloads_that_need_a_judgement_are_refused() -> None:
    def said(**spec: Any) -> str | None:
        obj = deployment()
        obj["spec"].update(spec)
        obj["status"] = {"availableReplicas": 2}
        return blast.check(PROBE, obj, nothing)

    assert said() is None
    assert "paused" in (said(paused=True) or "")
    assert "40 replicas" in (said(replicas=40) or "")
    assert "scaled to zero" in (said(replicas=0) or "")
    assert "Recreate" in (said(strategy={"type": "Recreate"}) or "")
    system = PROBE.model_copy(
        update={"target": WEB.model_copy(update={"namespace": "kube-system"})}
    )
    assert "system namespace" in (blast.check(system, deployment(), nothing) or "")
    daemon = PROBE.model_copy(update={"target": WEB.model_copy(update={"kind": "DaemonSet"})})
    assert "every node" in (blast.check(daemon, deployment(), nothing) or "")
    helm = deployment(annotations={"meta.helm.sh/release-name": "shop"})
    assert "Helm manages this object" in (blast.check(PROBE, helm, nothing) or "")


def test_a_service_that_still_reaches_pods_is_left_alone() -> None:
    service = {"metadata": {"name": "web"}, "spec": {"selector": {"app": "wbe"}}}
    target = Target(kind="Service", namespace="shop", name="web")
    change = SetSelector(target=target, key="app", was="wbe", value="web")
    ready = {"status": {"conditions": [{"type": "Ready", "status": "True"}]}}
    asked: list[Any] = []

    def pods(kind: str, name: str | None, selector: dict[str, str] | None) -> list[Any]:
        asked.append((kind, name, selector))
        return [ready]

    assert "still reaches ready pods" in (blast.check(change, service, pods) or "")
    assert asked == [("Pod", None, {"app": "wbe"})]
    assert blast.check(change, service, nothing) is None
    assert "could not see" in (blast.check(change, service, lambda *_: None) or "")


def test_an_autoscaler_that_would_resize_at_once_is_left_alone() -> None:
    target = Target(kind="HorizontalPodAutoscaler", namespace="shop", name="web")
    change = SetScaleTarget(target=target, was="wbe", value="web")
    hpa = {
        "metadata": {"name": "web"},
        "spec": {
            "scaleTargetRef": {"kind": "Deployment", "name": "wbe"},
            "minReplicas": 2,
            "maxReplicas": 5,
        },
    }

    def cluster(replicas: int, others: list[Any]) -> blast.Reader:
        def read(kind: str, name: str | None, _selector: Any) -> list[Any]:
            return [{"spec": {"replicas": replicas}}] if kind == "Deployment" else others

        return read

    assert blast.check(change, hpa, cluster(3, [hpa])) is None
    assert "resized at once" in (blast.check(change, hpa, cluster(9, [])) or "")
    taken = {
        "metadata": {"name": "other"},
        "spec": {"scaleTargetRef": {"kind": "Deployment", "name": "web"}},
    }
    assert "already has an autoscaler" in (blast.check(change, hpa, cluster(3, [taken])) or "")


def test_an_ingress_whose_service_is_back_is_left_alone() -> None:
    target = Target(kind="Ingress", namespace="shop", name="web")
    at = "/spec/rules/0/http/paths/0/backend/service/name"
    change = SetIngressBackend(target=target, pointer=at, was="wbe", value="web")
    ingress = {"metadata": {"name": "web"}, "spec": {}}

    def services(*names: str) -> blast.Reader:
        return lambda _kind, name, _selector: [{}] if name in names else []

    assert blast.check(change, ingress, services("web")) is None
    assert "exists now" in (blast.check(change, ingress, services("web", "wbe")) or "")
    assert "could not be read" in (blast.check(change, ingress, services()) or "")


# --- From the independent review of 2026-12-31 --------------------------------------------------


def test_an_image_is_never_changed_without_a_person(
    client: TestClient, cluster: FakeCluster, verdicts: list[str]
) -> None:
    """H1: a tag taken from another pod would let anyone who may create a pod roll a Deployment
    to a version of their choice."""
    allow(client)
    project = client.get("/api/v1/projects").json()[0]["id"]
    saved = client.put(f"/api/v1/autofix/projects/{project}", json=[{"kind": "image"}])
    assert saved.status_code == 422
    assert "image" not in [k["id"] for k in client.get("/api/v1/autofix").json()["kinds"]]
    assert engine.eligible(report(IMAGE).diagnoses[0]) is None
    assert consider(report(IMAGE)) == [] and runs() == [] and cluster.writes == 0


def test_the_reviewers_image_scenario_is_not_a_missing_tag() -> None:
    """H1, from the reviewer's probe: an expired pull secret and an unrelated pod with another
    tag. The cause is no longer "not found", and nothing is proposed as a change."""
    from kubeiq.agent.diagnosis import from_rules
    from tests.test_detectors import bundle, container, event, only_incident, pod

    image_name = "registry.example.com/acme/app"
    bad = pod(
        name="web-7d9f-x1",
        app="web",
        containers=[
            container(
                name="app", state="waiting", reason="ImagePullBackOff", image=f"{image_name}:5.0"
            )
        ],
    )
    other = pod(
        name="debug-1",
        app="debug",
        unhealthy=False,
        containers=[
            container(name="sh", image=f"{image_name}:0.1-debug", state="running", ready=True)
        ],
    )
    said = (
        f'failed to pull and unpack image "{image_name}:5.0": failed to resolve reference: pull '
        "access denied, repository does not exist or may require authorization: server message: "
        "insufficient_scope: authorization failed"
    )
    found = bundle(pods=[bad, other], events=[event(bad.ref, "Failed", said)])
    diagnosis = from_rules(only_incident(found), found)
    assert "not found" not in diagnosis.root_cause and "pull secret" in diagnosis.root_cause
    assert diagnosis.change is None and engine.eligible(diagnosis) is None
    assert not any("0.1-debug" in command for command in diagnosis.commands)

    # A tag that really is missing: the suggestion stays, and says where it was seen.
    gone = bundle(
        pods=[bad, other],
        events=[event(bad.ref, "Failed", f"manifest for {image_name}:5.0 not found")],
    )
    manual = from_rules(only_incident(gone), gone)
    assert manual.change is not None and engine.eligible(manual) is None
    assert any("Another pod in the namespace runs" in step for step in manual.fix_steps)


EVIL = {
    "metadata": {
        "name": "web-5d9c7-evil",
        "uid": "p9",
        "ownerReferences": [
            {"kind": "ReplicaSet", "name": "web-5d9c7", "uid": "made-up", "controller": True}
        ],
    }
}


def test_a_pod_that_only_looks_like_the_workloads_gets_nothing(
    client: TestClient, verdicts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """M1, and the second review: a pod with the labels and a made-up owner reference is tied to
    the Deployment by name. It must not get a request in front of an editor, a message, a place
    in the hourly limit or the workload's one try of the day."""
    fake = FakeCluster((PATH, deployment()), *owned_pods(EVIL))
    monkeypatch.setattr(live, "request", fake.request)
    allow(client, mode="approval")
    before = (len(recorded()), announced())
    spoofed = report(affected=[REF, POD, "Pod/shop/web-5d9c7-evil"])
    assert consider(spoofed) == [] and runs() == []
    assert (len(recorded()), announced()) == before and fake.writes == 0
    # The real problem, on the workload's own pod, still has its try.
    consider()
    assert [r.status for r in runs()] == ["pending"]


def test_a_pod_that_appears_between_the_scan_and_the_fix_stops_it(
    client: TestClient, verdicts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner check is made again when the fix runs, on what the second scan names."""
    fake = FakeCluster((PATH, deployment()), *owned_pods(EVIL))
    monkeypatch.setattr(live, "request", fake.request)
    allow(client)
    ids = consider()
    spoofed = report(affected=[REF, POD, "Pod/shop/web-5d9c7-evil"])

    async def scan(_api: Any, scope: Any, *_: Any, **__: Any) -> DiagnosisReport:
        return spoofed.model_copy(update={"namespace": scope.namespace})

    monkeypatch.setattr(engine, "diagnose", scan)
    run_all(ids)
    (run,) = runs()
    assert run.status == "refused" and fake.writes == 0
    assert "web-5d9c7-evil" in (run.detail or "") and "not owned" in (run.detail or "")


def test_owner_chains_are_read_by_uid_and_by_name() -> None:
    web = deployment()

    def controlled(kind: str, uid: str, name: str = "") -> dict[str, Any]:
        return {"kind": kind, "uid": uid, "name": name, "controller": True}

    sets = {
        "web-1": {"metadata": {"uid": "rs1", "ownerReferences": [controlled("Deployment", "u1")]}},
        "api-1": {"metadata": {"uid": "rs2", "ownerReferences": [controlled("Deployment", "u2")]}},
    }
    pods = {
        "a": [controlled("ReplicaSet", "rs1", "web-1")],
        "b": [controlled("ReplicaSet", "rs2", "api-1")],  # another Deployment's
        "c": [controlled("Deployment", "u1", "web")],  # no ReplicaSet between
        "d": [controlled("ReplicaSet", "made-up", "web-1")],  # the right name, another uid
        "e": [controlled("ReplicaSet", "rs9", "gone-1")],  # a ReplicaSet that is not there
        "db-0": [controlled("StatefulSet", "u1", "web")],
    }
    asked: list[tuple[str, str | None]] = []

    def read(kind: str, name: str | None, _selector: Any) -> list[dict[str, Any]] | None:
        asked.append((kind, name))
        if name is None:
            return None  # a namespace too large to list: nothing may depend on it
        if kind == "ReplicaSet":
            return [sets[name]] if name in sets else []
        return [{"metadata": {"name": name, "ownerReferences": pods[name]}}] if name in pods else []

    assert blast.owned("Deployment", web, ["Pod/shop/a"], read) is None
    # As a real scan names them: the workload itself beside its pod (seen on a kind cluster).
    assert blast.owned("Deployment", web, ["Deployment/shop/web", "Pod/shop/a"], read) is None
    for stranger in ("b", "c", "d", "e", "zz"):
        answer = blast.owned("Deployment", web, ["Pod/shop/a", f"Pod/shop/{stranger}"], read)
        assert "not owned" in (answer or ""), stranger
    assert "it is gone" in (blast.owned("Deployment", web, ["Pod/shop/zz"], read) or "")
    assert "could not tie" in (blast.owned("Deployment", web, [], read) or "")
    assert "could not tie" in (blast.owned("Deployment", web, ["Deployment/shop/web"], read) or "")
    assert "could not read" in (
        blast.owned("Deployment", web, ["Pod/shop/a"], lambda *_: None) or ""
    )
    assert blast.owned("StatefulSet", web, ["Pod/shop/db-0"], read) is None
    assert "not owned" in (blast.owned("StatefulSet", web, ["Pod/shop/a"], read) or "")
    many = [f"Pod/shop/p{i}" for i in range(blast.MAX_PODS + 1)]
    assert "too many" in (blast.owned("Deployment", web, many, read) or "")
    assert all(name is not None for _, name in asked)  # never a list of the namespace


def test_a_namespace_with_many_objects_is_read_in_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """Second review: one page of 200 and no more refused every fix in an ordinary namespace."""
    pages = {"": ("x", 200), "x": ("y", 200), "y": ("", 5)}
    seen: list[str] = []

    def get(_api: Any, path: str, query: list[tuple[str, Any]]) -> dict[str, Any]:
        token = dict(query).get("continue", "")
        seen.append(token)
        following, count = pages[token]
        return {"metadata": {"continue": following}, "items": [{"metadata": {}}] * count}

    monkeypatch.setattr(engine.live, "get", get)
    read = engine._reader(None, "shop")  # type: ignore[arg-type]
    assert len(read("ReplicaSet", None, None) or []) == 405 and seen == ["", "x", "y"]
    monkeypatch.setattr(engine, "LIST_PAGES", 2)
    assert read("Pod", None, {"app": "web"}) is None  # more than is read: not "none"


def test_only_a_killed_containers_memory_limit_is_raised_and_only_so_far(
    client: TestClient, cluster: FakeCluster, verdicts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """M2: no constant request, no half-a-node request, and a ceiling on the doubling."""
    allow(client)
    constant = SetResource(target=WEB, section="requests", resource="cpu", value="100m")
    half_a_node = SetResource(
        target=WEB, container="app", section="requests", resource="memory", was="64Gi", value="8Gi"
    )
    cpu_limit = MEMORY.model_copy(update={"resource": "cpu", "was": "1", "value": "2"})
    for change in (constant, half_a_node, cpu_limit):
        assert engine.eligible(report(change).diagnoses[0]) is None

    now = datetime.now(UTC)
    current = MEMORY

    async def scan(_api: Any, scope: Any, *_: Any, **__: Any) -> DiagnosisReport:
        return report(current).model_copy(update={"namespace": scope.namespace})

    monkeypatch.setattr(engine, "diagnose", scan)
    run_all(consider(report(MEMORY), now))
    assert runs()[-1].status == "fixed" and memory(cluster) == "256Mi"  # 64Mi was the first

    # The next day it is killed again: 256Mi -> 512Mi would be 8 times the first limit.
    current = MEMORY.model_copy(update={"was": "256Mi", "value": "512Mi"})
    assert consider(report(current), now + timedelta(hours=25)) == []
    last = runs()[-1]
    assert last.status == "refused" and "4 times the 64Mi" in (last.detail or "")
    assert memory(cluster) == "256Mi" and cluster.writes == 1

    # And never above the absolute amount, whatever the first limit was.
    big = MEMORY.model_copy(update={"was": "6Gi", "value": "12Gi"})
    other = report(big).diagnoses[0].model_copy(update={"workload": "Deployment/shop/big"})
    found = report().model_copy(update={"diagnoses": [other]})
    assert consider(found, now + timedelta(hours=26)) == []
    assert "above 8Gi" in (runs()[-1].detail or "")

    state = client.get("/api/v1/autofix").json()
    assert (state["memory_times"], state["memory_max_mi"]) == (4, 8192)
    wider = {"enabled": True, "memory_times": 8, "memory_max_mi": 16384}
    assert client.put("/api/v1/autofix", json=wider).json()["memory_times"] == 8
    assert client.put("/api/v1/autofix", json=wider | {"memory_times": 99}).status_code == 422


def test_an_approval_is_for_the_change_that_was_shown(
    client: TestClient, cluster: FakeCluster, verdicts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """M3: between the request and the yes the rules may propose something else."""
    allow(client, mode="approval")
    consider()
    (waiting,) = runs()
    assert waiting.change and '"port":80' in waiting.change
    other = PROBE.model_copy(update={"port": 9999})

    async def scan(_api: Any, scope: Any, *_: Any, **__: Any) -> DiagnosisReport:
        return report(other).model_copy(update={"namespace": scope.namespace})

    monkeypatch.setattr(engine, "diagnose", scan)
    monkeypatch.setattr(engine.runner, "start", lambda _registry, _ids: None)
    url = f"/api/v1/autofix/runs/{waiting.id}/decision"
    assert client.post(url, json={"approve": True}).status_code == 200
    run_all([waiting.id])
    (run,) = runs()
    assert run.status == "gone" and cluster.writes == 0 and port(cluster) == 8081
    assert "not the one this request was for" in (run.detail or "")
    assert run.summary.startswith("Point the readiness probe") and "80" in run.summary


def test_a_paused_project_neither_starts_nor_takes_a_yes(
    client: TestClient, cluster: FakeCluster, verdicts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """M4: paused was only looked at when a scan came in."""
    project = allow(client, mode="approval")
    consider()
    (waiting,) = runs()
    in_db(lambda session: policy.pause(session, project, "A fix could not be put back"))
    url = f"/api/v1/autofix/runs/{waiting.id}/decision"
    refused = client.post(url, json={"approve": True})
    assert refused.status_code == 409 and "paused" in refused.json()["detail"]
    assert runs()[0].status == "pending"

    # A run that was already on its way when the project was paused stops too.
    async def start(session: Any) -> None:
        await session.execute(update(AutofixRun).values(status="running"))

    in_db(start)
    run_all([waiting.id])
    assert runs()[0].status == "refused" and "paused" in (runs()[0].detail or "")
    assert cluster.writes == 0


def test_the_most_careful_project_wins(
    client: TestClient, cluster: FakeCluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A project that holds the whole cluster cannot turn fixes on in a namespace that another
    project also holds and has not allowed."""
    allow(client)
    rule = in_db(lambda s: policy.rule_for(s, CLUSTER, "shop", "probe_port"))
    assert rule is not None and rule.mode == "auto"
    wide = {
        "name": "Platform",
        "scopes": [{"cluster_id": CLUSTER, "namespaces": []}],
        "members": [],
    }
    monkeypatch.setattr(plan, "max_projects", lambda: 9)
    made = client.post("/api/v1/projects", json=wide)
    assert made.status_code == 201, made.text
    assert in_db(lambda s: policy.rule_for(s, CLUSTER, "shop", "probe_port")) is None
    client.put(
        f"/api/v1/autofix/projects/{made.json()['id']}",
        json=[{"kind": "probe_port", "mode": "approval"}],
    )
    both = in_db(lambda s: policy.rule_for(s, CLUSTER, "shop", "probe_port"))
    assert both is not None and both.mode == "approval"


def test_a_second_copy_of_kubeiq_leaves_a_live_run_alone(
    client: TestClient, cluster: FakeCluster, verdicts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run that said it was alive a moment ago belongs to another process."""
    allow(client)
    (run_id,) = consider()
    slept: list[float] = []

    async def no_sleep(seconds: float) -> None:
        slept.append(seconds)
        async with engine.get_sessionmaker()() as session:  # the other process finishes it
            await session.execute(update(AutofixRun).values(status="fixed"))
            await session.commit()

    monkeypatch.setattr(engine.asyncio, "sleep", no_sleep)
    asyncio.run(engine.resume(get_registry()))
    assert slept and runs()[0].status == "fixed" and runs()[0].detail is None
    assert cluster.writes == 0

    async def claim_twice(session: Any) -> tuple[bool, bool]:
        await session.execute(update(AutofixRun).values(status="running"))
        await session.commit()
        run = await engine.get(session, run_id)
        assert run is not None
        seen = run.heartbeat_at
        first = await engine._take_over(session, run)
        session.expunge(run)
        run.heartbeat_at = seen  # what a second process still believes
        return first, await engine._take_over(session, run)

    assert in_db(claim_twice) == (True, False)


def test_a_check_that_breaks_does_not_leave_a_fix_unwatched(
    client: TestClient, cluster: FakeCluster, verdicts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    allow(client)

    async def broken(_fix_id: str, _registry: Any) -> None:
        raise RuntimeError("the database went away")

    monkeypatch.setattr(engine.checker, "run", broken)
    run_all(consider())
    (run,) = runs()
    assert run.status == "stuck" and "could not be checked" in (run.detail or "")
    assert client.get("/api/v1/autofix").json()["projects"][0]["paused"]


def test_a_scan_that_cannot_be_looked_at_is_on_record(
    client: TestClient, cluster: FakeCluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    allow(client)

    async def broken(*_: Any) -> list[str]:
        raise RuntimeError("no such table")

    monkeypatch.setattr(engine, "_consider", broken)
    assert consider() == []
    assert recorded()[-1][1] is False and "was not looked at" in recorded()[-1][2]


def test_an_object_that_changes_during_the_check_is_checked_again(
    client: TestClient, cluster: FakeCluster, verdicts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guards looked at one copy; the patch must be bound to the same one. A status update
    in between (a workload that crashes has many) is a reason to check again, not to give up."""
    allow(client)
    real = engine.blast.check
    writes = [1]  # how many times someone else writes right after the check

    def check_then_someone_writes(*args: Any) -> str | None:
        answer = real(*args)
        if writes[0]:
            writes[0] -= 1
            cluster.touch(PATH)
        return answer

    monkeypatch.setattr(engine.blast, "check", check_then_someone_writes)
    run_all(consider())
    (run,) = runs()
    assert run.status == "fixed" and cluster.writes == 1 and port(cluster) == 80


def test_an_object_that_never_holds_still_does_not_use_up_the_try(
    client: TestClient, cluster: FakeCluster, verdicts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Second review: a crash-looping workload's version moves all the time. Giving up on it is
    not the problem's one try of the day, and nobody is messaged about it."""
    allow(client)
    real = engine.blast.check
    moving = [True]

    def check_then_someone_writes(*args: Any) -> str | None:
        answer = real(*args)
        if moving[0]:
            cluster.touch(PATH)
        return answer

    monkeypatch.setattr(engine.blast, "check", check_then_someone_writes)
    told = announced()
    for _ in range(policy.RETRIES):
        run_all(consider())
    assert [r.status for r in runs()] == ["retry"] * policy.RETRIES and cluster.writes == 0
    assert "kept changing" in (runs()[0].detail or "") and announced() == told
    assert "kept changing" in recorded()[-1][2]  # on record all the same
    assert consider() == []  # that often, and then it waits for tomorrow

    # A conflict at the write itself is the same thing: the API server refuses a moved object.
    moving[0] = False
    later = datetime.now(UTC) + timedelta(hours=25)

    def conflict(dry: bool) -> None:
        if not dry:
            cluster.before = None
            cluster.touch(PATH)

    cluster.before = conflict
    run_all(consider(now=later))
    # Two writes arrived: the one the API server refused, and the one after a new check.
    assert runs()[-1].status == "fixed" and cluster.writes == 2 and port(cluster) == 80


def test_a_run_says_it_is_alive_while_it_works(
    client: TestClient, cluster: FakeCluster, verdicts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Second review: the check takes three minutes. A run that is slow but alive must not look
    silent to a second copy of KubeiQ."""
    allow(client)
    (run_id,) = consider()
    monkeypatch.setattr(engine, "BEAT", timedelta(milliseconds=10))
    first = runs()[0].heartbeat_at

    async def slow_check(fix_id: str, _registry: Any) -> None:
        await asyncio.sleep(0.15)
        async with engine.get_sessionmaker()() as session:
            await session.execute(update(Fix).where(Fix.id == fix_id).values(verdict="fixed"))
            await session.commit()

    seen: list[Any] = []

    async def watch() -> None:
        task = asyncio.create_task(engine.execute(get_registry(), run_id))
        while not task.done():
            async with engine.get_sessionmaker()() as session:
                run = await engine.get(session, run_id)
                if run is not None and run.status == "applied":
                    seen.append(run.heartbeat_at)
            await asyncio.sleep(0.02)
        await task

    monkeypatch.setattr(engine.checker, "run", slow_check)
    asyncio.run(watch())
    assert runs()[0].status == "fixed"
    assert len(set(seen)) > 1 and max(seen) > first  # it moved while the check ran


def test_an_undo_someone_else_holds_is_not_a_failure(
    client: TestClient, cluster: FakeCluster, verdicts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Second review: a run whose undo is refused because another copy of KubeiQ (or a person)
    is already putting the fix back did not get stuck, and the project is not paused for it."""
    allow(client)

    verdicts.append("failing")
    real_sleep = asyncio.sleep
    waited: list[float] = []

    async def lost_the_claim(_caller: Any, fix: Fix, _confirm: Any) -> Fix:
        async with engine.get_sessionmaker()() as session:
            await session.execute(update(Fix).where(Fix.id == fix.id).values(status="undoing"))
            await session.commit()
        raise HTTPException(status_code=409, detail="Someone else is undoing this fix")

    async def then_it_finishes(seconds: float) -> None:
        if seconds != 1:  # the heartbeat's own sleep
            return await real_sleep(seconds)
        waited.append(seconds)
        async with engine.get_sessionmaker()() as session:
            await session.execute(update(Fix).values(status="undone", undone_by="ed"))
            await session.commit()

    monkeypatch.setattr(engine.fixes, "undo", lost_the_claim)
    monkeypatch.setattr(engine.asyncio, "sleep", then_it_finishes)
    run_all(consider())
    (run,) = runs()
    assert run.status == "reverted" and "put back by ed" in (run.detail or "") and waited
    assert not client.get("/api/v1/autofix").json()["projects"][0]["paused"]


def test_an_undo_in_progress_when_the_check_ends_is_waited_for(
    client: TestClient, cluster: FakeCluster, verdicts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    allow(client)

    async def someone_is_undoing(fix_id: str, _registry: Any) -> None:
        async with engine.get_sessionmaker()() as session:
            await session.execute(
                update(Fix).where(Fix.id == fix_id).values(verdict="failing", status="undoing")
            )
            await session.commit()

    monkeypatch.setattr(engine.checker, "run", someone_is_undoing)
    monkeypatch.setattr(engine, "UNDO_WAIT", 0)
    run_all(consider())
    (run,) = runs()
    assert run.status == "stuck" and "did not finish" in (run.detail or "")


def test_a_run_another_copy_finished_is_left_as_it_ended(
    client: TestClient, cluster: FakeCluster, verdicts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    allow(client)

    async def the_other_copy_ends_it(fix_id: str, _registry: Any) -> None:
        async with engine.get_sessionmaker()() as session:
            await session.execute(
                update(Fix).where(Fix.id == fix_id).values(verdict="failing", status="undone")
            )
            await session.execute(update(AutofixRun).values(status="reverted", detail="theirs"))
            await session.commit()

    monkeypatch.setattr(engine.checker, "run", the_other_copy_ends_it)
    before = len(announced())
    run_all(consider())
    (run,) = runs()
    assert (run.status, run.detail) == ("reverted", "theirs")
    assert len(announced()) == before + 1  # "Applied a fix", and no second ending


def test_a_small_limit_gets_its_first_step(
    client: TestClient, cluster: FakeCluster, verdicts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Second review: 16Mi -> 256Mi is 16 times the limit, and was refused every day."""
    allow(client)
    container = cluster.objects[PATH]["spec"]["template"]["spec"]["containers"][0]
    container["resources"] = {"limits": {"memory": "16Mi"}}
    small = MEMORY.model_copy(update={"was": "16Mi", "value": "256Mi"})

    async def scan(_api: Any, scope: Any, *_: Any, **__: Any) -> DiagnosisReport:
        return report(small).model_copy(update={"namespace": scope.namespace})

    monkeypatch.setattr(engine, "diagnose", scan)
    now = datetime.now(UTC)
    run_all(consider(report(small), now))
    assert runs()[-1].status == "fixed" and memory(cluster) == "256Mi"
    # The step after it is a person's: 512Mi is far from what the container started with.
    again = MEMORY.model_copy(update={"was": "256Mi", "value": "512Mi"})
    assert consider(report(again), now + timedelta(hours=25)) == []
    assert "4 times the 16Mi" in (runs()[-1].detail or "")


def test_a_probe_is_moved_only_from_a_port_that_refuses() -> None:
    """Second review: the ports a container declares are a note, not what it listens on. A probe
    that gets an answer (a 404, a timeout) may be on the right port: a person decides."""
    assert engine.eligible(report(PROBE).diagnoses[0]) is not None
    answered = PROBE.model_copy(update={"refused": False})
    assert engine.eligible(report(answered).diagnoses[0]) is None


def test_nobody_can_be_called_what_kubeiq_calls_itself(client: TestClient) -> None:
    for name in ("kubeiq-autofix", "kubeiq"):
        made = client.post("/api/v1/users", json={"username": name, "password": "long-enough-1"})
        assert made.status_code == 422, name


def test_a_workload_right_sizing_still_watches_is_left_to_it(
    client: TestClient, cluster: FakeCluster, verdicts: list[str]
) -> None:
    """Both change the memory limit. Whoever came second would take the first for a person, and
    the limit from before both would be lost."""
    allow(client)

    async def sized(session: Any, status: str = "applied") -> None:
        row = await session.get(CostChange, "c1") or CostChange(
            id="c1", cluster_id=CLUSTER, namespace="shop", kind="Deployment", name="web"
        )
        row.status = status
        session.add(row)
        await session.commit()

    in_db(sized)
    assert consider() == [] and runs() == []  # nothing stored: it is not the one try of the day
    in_db(lambda session: sized(session, "kept"))
    (run_id,) = consider()
    in_db(lambda session: sized(session, "applying"))  # it started while this one waited
    before = port(cluster)
    run_all([run_id])
    assert runs()[0].status == "retry" and port(cluster) == before


def test_a_sleeping_namespace_is_left_alone(client: TestClient, cluster: FakeCluster) -> None:
    allow(client)

    async def sleep(session: Any, state: str = "asleep") -> None:
        row = await session.get(CostSleep, "s1") or CostSleep(
            id="s1", cluster_id=CLUSTER, namespace="shop", wake_at="08:00", sleep_at="19:00"
        )
        row.state = state
        session.add(row)
        await session.commit()

    for state in ("falling", "asleep"):
        in_db(lambda session, state=state: sleep(session, state))
        assert consider() == [] and runs() == []
    in_db(lambda session: sleep(session, "awake"))
    assert len(consider()) == 1


def test_ended_runs_do_not_stay_for_ever(client: TestClient, cluster: FakeCluster) -> None:
    now = datetime.now(UTC)

    async def old(session: Any) -> None:
        for name, days, ended in (
            ("a", 500, True),
            ("b", 500, False),
            ("c", 300, True),
            ("d", 500, True),  # where the memory of a container started, for the ceiling
        ):
            at = now - timedelta(days=days)
            session.add(
                AutofixRun(
                    id=name,
                    project_id="p",
                    cluster_id=CLUSTER,
                    namespace="shop",
                    workload=name,
                    kind="resource" if name == "d" else "probe",
                    problem="x",
                    mode="auto",
                    status="fixed" if ended else "running",
                    created_at=at,
                    finished_at=at if ended else None,
                )
            )
        await session.commit()

    in_db(old)
    in_db(lambda session: engine.expire(session, now))
    assert sorted(r.id for r in runs()) == ["b", "c", "d"]


def test_right_sizing_that_starts_between_the_review_and_the_write_wins(
    client: TestClient,
    cluster: FakeCluster,
    verdicts: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    allow(client)
    (run_id,) = consider()
    reviewed = engine._reviewed

    async def then_sized(session: Any, *args: Any) -> Any:
        fix = await reviewed(session, *args)
        async with get_sessionmaker()() as other:
            other.add(
                CostChange(
                    id="c1",
                    cluster_id=CLUSTER,
                    namespace="shop",
                    kind="Deployment",
                    name="web",
                    status="applying",
                )
            )
            await other.commit()
        return fix

    monkeypatch.setattr(engine, "_reviewed", then_sized)
    before = port(cluster)
    run_all([run_id])
    assert runs()[0].status == "retry" and port(cluster) == before
