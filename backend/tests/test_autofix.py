"""Automatic fixes (ADR 0070): off unless three switches are on, rules only, checked, put back
when they did not work, limited, and recorded."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from kubeiq.agent.diagnosis import Diagnosis, DiagnosisReport
from kubeiq.autofix import blast, delivery, engine, policy
from kubeiq.clusters.registry import get_registry
from kubeiq.db.models import AlertOutbox, AuditEvent, AutofixRun, Fix, Investigation
from kubeiq.detectors.changes import (
    Change,
    SetEnv,
    SetImage,
    SetIngressBackend,
    SetScaleTarget,
    SetSelector,
    Target,
)
from kubeiq.detectors.models import Severity
from kubeiq.fixes import live
from tests.fake_cluster import FakeCluster
from tests.test_api_tokens import CLUSTER, member, new_token, sign_in, with_token
from tests.test_fixes import IMAGE, PATH, REF, deployment, image, in_db

PRODUCTION = [{"name": "production", "color": "red"}]


def report(change: Change | None = IMAGE, source: str = "rules", **more: Any) -> DiagnosisReport:
    diagnosis = Diagnosis(
        incident_id=REF,
        title="web: ImagePullBackOff",
        workload=REF,
        severity=Severity.CRITICAL,
        root_cause="bad tag",
        explanation="...",
        confidence=92,
        source=source,  # type: ignore[arg-type]
        change=change,
        problem="ImagePullBackOff",
        **more,
    )
    return DiagnosisReport(
        cluster_id=CLUSTER, namespace=None, healthy=False, diagnoses=[diagnosis], duration_seconds=0
    )


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> FakeCluster:
    fake = FakeCluster((PATH, deployment()))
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
    """The three switches: changes, automatic fixes, and the image kind in the one project."""
    member(client, "ed", ["shop"], role="editor")
    assert client.put("/api/v1/settings/changes", json={"enabled": True}).status_code == 200
    assert client.put("/api/v1/autofix", json={"enabled": True}).status_code == 200
    project = client.get("/api/v1/projects").json()[0]["id"]
    saved = client.put(
        f"/api/v1/autofix/projects/{project}",
        json=[{"kind": "image", "mode": mode, "production": production}],
    )
    assert saved.status_code == 200, saved.text
    return str(project)


def consider(found: DiagnosisReport | None = None, now: datetime | None = None) -> list[str]:
    return asyncio.run(engine.consider(found or report(), now))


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
    kinds = [{"kind": "image", "mode": "auto"}]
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
    assert run.status == "fixed" and image(cluster) == "nginx:1.27"
    assert run.investigation_id and run.fix_id

    async def proof(session: Any) -> tuple[str | None, str, str]:
        investigation = await session.get(Investigation, run.investigation_id)
        fix = await session.get(Fix, run.fix_id)
        return investigation.origin, fix.username, fix.status

    assert in_db(proof) == (f"autofix:{run.id}", "kubeiq-autofix", "applied")
    log = recorded()
    assert [who for who, _, _ in log] == ["kubeiq-autofix"] * 2
    assert log[0][2].startswith("Applied a fix: Set the image") and log[1][2].startswith("Fixed")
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
    assert image(cluster) == "nginx:bad" and cluster.writes == 2
    assert [ok for _, ok, _ in recorded("k8s.fix.undo")] == [True]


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
    assert waiting["can_decide"] is True and waiting["summary"].startswith("Use image nginx:1.27")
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
    assert runs()[0].status == "fixed" and image(cluster) == "nginx:1.27"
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
        json=[{"kind": "image", "mode": "auto", "production": True}],
    )
    run_all(consider(now=datetime.now(UTC) + timedelta(hours=25)))
    assert runs()[-1].status == "fixed" and image(cluster) == "nginx:1.27"


def test_an_object_that_gitops_manages_is_left_alone(
    client: TestClient, verdicts: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    owned = deployment(
        annotations={"argocd.argoproj.io/tracking-id": "shop:apps/Deployment:shop/web"}
    )
    fake = FakeCluster((PATH, owned))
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
    assert proposed == [f"{REF}:image"]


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
        # Someone changed the image again before KubeiQ could put it back.
        spec = cluster.objects[PATH]["spec"]["template"]["spec"]
        spec["containers"][0]["image"] = "nginx:1.28"
        async with engine.get_sessionmaker()() as session:
            await session.execute(update(Fix).where(Fix.id == fix_id).values(verdict="failing"))
            await session.commit()

    monkeypatch.setattr(engine.checker, "run", check)
    run_all(consider())
    (run,) = runs()
    assert run.status == "stuck" and "could not be put back" in (run.detail or "")
    assert image(cluster) == "nginx:1.28"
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
    assert runs()[0].status == "applied" and image(cluster) == "nginx:1.27"

    async def unknown(fix_id: str, _registry: Any) -> None:
        async with engine.get_sessionmaker()() as session:
            await session.execute(update(Fix).where(Fix.id == fix_id).values(verdict="unknown"))
            await session.commit()

    monkeypatch.setattr(engine.checker, "run", unknown)
    asyncio.run(engine.resume(get_registry()))
    assert runs()[0].status == "reverted" and image(cluster) == "nginx:bad"


def test_the_account_of_a_fix_reaches_one_namespace() -> None:
    who = engine.actor(CLUSTER, "shop")
    assert who.access.can("fix", CLUSTER, "shop")
    assert not who.access.can("fix", CLUSTER, "payments")
    assert not who.access.can("fix", CLUSTER, None)
    assert not who.access.can("delete", CLUSTER, "shop")
    assert not who.access.can("exec", CLUSTER, "shop") and not who.is_admin


# --- Blast radius ------------------------------------------------------------------------------

WEB = Target(kind="Deployment", namespace="shop", name="web")


def nothing(_kind: str, _name: str | None, _selector: dict[str, str] | None) -> list[Any]:
    return []


def test_workloads_that_need_a_judgement_are_refused() -> None:
    def said(**spec: Any) -> str | None:
        obj = deployment()
        obj["spec"].update(spec)
        obj["status"] = {"availableReplicas": 2}
        return blast.check(IMAGE, obj, nothing)

    assert said() is None
    assert "paused" in (said(paused=True) or "")
    assert "40 replicas" in (said(replicas=40) or "")
    assert "scaled to zero" in (said(replicas=0) or "")
    assert "Recreate" in (said(strategy={"type": "Recreate"}) or "")
    system = IMAGE.model_copy(
        update={"target": WEB.model_copy(update={"namespace": "kube-system"})}
    )
    assert "system namespace" in (blast.check(system, deployment(), nothing) or "")
    daemon = IMAGE.model_copy(update={"target": WEB.model_copy(update={"kind": "DaemonSet"})})
    assert "every node" in (blast.check(daemon, deployment(), nothing) or "")
    helm = deployment(annotations={"meta.helm.sh/release-name": "shop"})
    assert "Helm manages this object" in (blast.check(IMAGE, helm, nothing) or "")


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
