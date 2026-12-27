"""Watch: incidents open, stay, resolve and come back; alerts carry the root cause and the fix;
people see only the incidents of what they may read; the model stays inside its daily budget."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kubeiq.agent import budget
from kubeiq.agent.budget import Spend
from kubeiq.agent.connection import Connection, Task
from kubeiq.agent.diagnosis import Diagnosis, DiagnosisReport
from kubeiq.collectors.models import Gap
from kubeiq.core.config import Settings
from kubeiq.db.session import get_sessionmaker
from kubeiq.notifications import engine as alerts
from kubeiq.watch import engine, service
from tests.test_notifications import Registry, _watching
from tests.test_settings import KUBECONFIG

CLUSTER = "upload:staging/staging"
NOW = datetime(2026, 12, 21, 9, 14, tzinfo=UTC)
FIX = "kubectl set env deployment/payment DATABASE_URL=<database-url> -c app -n shop"


def diagnosis(workload: str = "Deployment/shop/payment", **kw: Any) -> Diagnosis:
    defaults: dict[str, Any] = {
        "incident_id": workload,
        "title": f"{workload.split('/')[-1]}: CrashLoopBackOff",
        "workload": workload,
        "severity": "critical",
        "root_cause": "Environment variable DATABASE_URL is missing",
        "explanation": "The container exits at startup.",
        "commands": [FIX],
        "confidence": 92,
        "source": "rules",
    }
    return Diagnosis(**(defaults | kw))


def report(*diagnoses: Diagnosis, gaps: list[Gap] | None = None) -> DiagnosisReport:
    return DiagnosisReport(
        cluster_id=CLUSTER,
        namespace=None,
        healthy=not diagnoses,
        diagnoses=list(diagnoses),
        gaps=gaps or [],
        duration_seconds=0.1,
    )


def sync(found: DiagnosisReport, minutes: int = 0) -> tuple[list[Any], list[Any]]:
    async def run() -> tuple[list[Any], list[Any]]:
        async with get_sessionmaker()() as session:
            return await service.sync(session, found, NOW + timedelta(minutes=minutes))

    return asyncio.run(run())


def incidents(client: TestClient, **params: Any) -> list[dict[str, Any]]:
    response = client.get("/api/v1/incidents", params=params)
    assert response.status_code == 200, response.text
    return list(response.json())


def project(client: TestClient) -> None:
    """Lists show the clusters of projects, so the cluster needs one."""
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    scopes = [{"cluster_id": CLUSTER, "namespaces": []}]
    client.post("/api/v1/projects", json={"name": "All", "scopes": scopes, "members": []})


def test_an_incident_opens_stays_resolves_and_comes_back(client: TestClient) -> None:
    project(client)
    opened, resolved = sync(report(diagnosis()))
    assert [i.workload for i in opened] == ["Deployment/shop/payment"] and not resolved

    opened, resolved = sync(report(diagnosis()), minutes=5)  # still there: the same incident
    assert not opened and not resolved
    (row,) = incidents(client)
    assert row["status"] == "open" and row["recurrence"] == 1
    assert row["type"] == "CrashLoopBackOff" and row["command"] == FIX
    assert row["first_seen"] != row["last_seen"]

    opened, resolved = sync(report(), minutes=10)  # a scan no longer finds it
    assert [i.status for i in resolved] == ["resolved"]
    assert incidents(client, status="open") == []

    sync(report(diagnosis()), minutes=30)  # it is back: a new incident that knows its history
    (again,) = incidents(client, status="open")
    assert again["id"] != row["id"] and again["recurrence"] == 2
    assert service.times_text(2) == "Second time in 7 days"


def test_a_scan_that_could_not_see_the_pods_resolves_nothing(client: TestClient) -> None:
    project(client)
    sync(report(diagnosis()))
    _, resolved = sync(report(gaps=[Gap(collector="pods", error="Forbidden")]), minutes=5)
    assert resolved == []
    assert [i["status"] for i in incidents(client)] == ["open"]


def test_the_models_answer_is_kept_while_the_problem_is_the_same(client: TestClient) -> None:
    project(client)
    sync(report(diagnosis(source="ai", root_cause="queue.concurrency is 0 in the ConfigMap")))
    sync(report(diagnosis(root_cause="config validation failed")), minutes=5)
    (row,) = incidents(client)
    assert row["source"] == "ai" and row["root_cause"].startswith("queue.concurrency")
    sync(report(diagnosis(title="payment: OOMKilled", root_cause="Memory limit too low")), 10)
    assert incidents(client)[0]["root_cause"] == "Memory limit too low"


def test_the_alert_says_why_and_how_to_fix_it(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = _watching(client, monkeypatch)
    monkeypatch.setattr(alerts, "observe", lambda *a: [])
    registry = Registry()
    registry.reachable = True
    sync(report(diagnosis(), diagnosis("Deployment/shop/web", severity="warning")))

    asyncio.run(alerts.evaluate(registry, NOW + timedelta(minutes=1)))  # type: ignore[arg-type]
    assert sent == []  # not failing long enough yet: a rollout that settles says nothing

    asyncio.run(alerts.evaluate(registry, NOW + timedelta(minutes=6)))  # type: ignore[arg-type]
    (alert,) = sent  # the warning is not worth a page
    assert alert.title == "Deployment payment in shop is failing on staging: CrashLoopBackOff"
    assert alert.text.splitlines() == [
        "Environment variable DATABASE_URL is missing",
        f"Fix: {FIX}",
        "Failing since 09:14 UTC",
    ]
    assert alert.key == f"workload.failing:{CLUSTER}:shop/Deployment/payment"

    sync(report(), minutes=20)
    asyncio.run(alerts.evaluate(registry, NOW + timedelta(minutes=21)))  # type: ignore[arg-type]
    assert sent[-1].resolved and sent[-1].title.startswith("Resolved: Deployment payment")


def test_people_see_only_the_incidents_they_may_read(client: TestClient) -> None:
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    user = client.post(
        "/api/v1/users", json={"username": "viewer", "password": "viewer-pass"}
    ).json()
    client.post(
        "/api/v1/projects",
        json={
            "name": "Shop",
            "scopes": [{"cluster_id": CLUSTER, "namespaces": ["shop"]}],
            "members": [{"user_id": user["id"], "role": "viewer"}],
        },
    )
    sync(report(diagnosis(), diagnosis("Deployment/billing/invoices")))
    viewer = TestClient(client.app)
    viewer.post("/api/v1/auth/login", json={"username": "viewer", "password": "viewer-pass"})
    assert [i["workload"] for i in incidents(viewer)] == ["Deployment/shop/payment"]
    assert len(incidents(client)) == 2

    assert viewer.put("/api/v1/watch", json={"enabled": False}).status_code == 403
    saved = client.put("/api/v1/watch", json={"interval_minutes": 15, "use_model": True}).json()
    assert saved["interval_minutes"] == 15 and saved["use_model"] and saved["enabled"]
    assert viewer.get("/api/v1/watch").json()["interval_minutes"] == 15


def test_a_scan_runs_rules_only_unless_the_model_is_turned_on(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _watching(client, monkeypatch)
    registry = Registry()
    registry.reachable = True
    seen: list[tuple[Any, Any]] = []

    async def fake_diagnose(api: Any, scope: Any, settings: Any, llm: Any, **kw: Any) -> Any:
        seen.append((llm, kw.get("skip_ai")))
        return report(diagnosis())

    monkeypatch.setattr(engine, "diagnose", fake_diagnose)

    async def get_llm(session: Any, base: Any, task: str) -> str:
        assert task == "watch"
        return "the-model"

    monkeypatch.setattr(engine, "get_llm", get_llm)

    assert asyncio.run(engine.scan_once(registry, NOW)) == 1  # type: ignore[arg-type]
    assert seen == [(None, set())]  # no model unless an admin asks for it
    assert [i["status"] for i in incidents(client)] == ["open"]

    client.put("/api/v1/watch", json={"use_model": True})
    asyncio.run(engine.scan_once(registry, NOW + timedelta(minutes=5)))  # type: ignore[arg-type]
    # The model is offered, but not for the incident it has already been open on.
    assert seen[-1] == ("the-model", {"Deployment/shop/payment"})

    registry.reachable = False  # an unreachable cluster is unknown, not healthy
    assert asyncio.run(engine.scan_once(registry, NOW + timedelta(minutes=10))) == 0  # type: ignore[arg-type]
    assert [i["status"] for i in incidents(client)] == ["open"]

    client.put("/api/v1/watch", json={"enabled": False})
    assert asyncio.run(engine.scan_once(registry, NOW + timedelta(minutes=15))) == 0  # type: ignore[arg-type]


def test_the_daily_model_budget(client: TestClient) -> None:
    async def run() -> tuple[bool, bool, bool, int]:
        capped = Settings(llm_daily_tokens=1000)
        async with get_sessionmaker()() as session:
            before = await budget.exhausted(session, capped)
        connection = Connection("c1", "Main", "openai/gpt-4.1")
        for prompt, completion in ((700, 200), (80, 40)):
            await budget.settle(None, Spend(connection, Task.WATCH, prompt, completion, None))
        async with get_sessionmaker()() as session:
            return (
                before,
                await budget.exhausted(session, capped),
                await budget.exhausted(session, Settings(llm_daily_tokens=0)),
                (await budget.day_total(session)).tokens,
            )

    assert asyncio.run(run()) == (False, True, False, 1020)
    ai = client.get("/api/v1/settings/ai").json()
    assert ai["tokens_today"] == 1020 and ai["daily_tokens"] == 0
    body = {"daily_tokens": 500000}
    assert client.put("/api/v1/settings/ai", json=body).json()["daily_tokens"] == 500000
