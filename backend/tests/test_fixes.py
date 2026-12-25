"""Apply Fix through the API: who may, what is refused, what is recorded, and what happens when
the cluster, another person or a restart gets in the way (ADR 0023)."""

import asyncio
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from kubeiq.agent.diagnosis import Diagnosis, DiagnosisReport
from kubeiq.collectors.models import (
    ContainerSnapshot,
    EvidenceBundle,
    Gap,
    PodSnapshot,
    Scope,
)
from kubeiq.db.models import AuditEvent, Fix, Investigation, InvestigationStatus
from kubeiq.db.session import get_sessionmaker
from kubeiq.detectors.changes import Change, SetEnv, SetImage, SetResource, Target
from kubeiq.detectors.models import Severity
from kubeiq.fixes import live, service, verify
from kubeiq.fixes.verify import Look, Rollout, look, rollout
from tests.fake_cluster import FakeCluster, refused
from tests.test_api_tokens import CLUSTER, member, new_token, sign_in, with_token

WEB = Target(kind="Deployment", namespace="shop", name="web")
PATH = "/apis/apps/v1/namespaces/shop/deployments/web"
IMAGE = SetImage(target=WEB, container="app", was="nginx:bad", image="nginx:1.27")
ENV = SetEnv(target=WEB, container="app", name="DATABASE_URL")
SECRET = "postgres://shop:hunter22@db/shop"  # noqa: S105 - made up
REF = "Deployment/shop/web"


def deployment(**meta: Any) -> dict[str, Any]:
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": "web",
            "namespace": "shop",
            "uid": "u1",
            "generation": 1,
            "labels": {},
            **meta,
        },
        "spec": {
            "replicas": 1,
            "template": {"spec": {"containers": [{"name": "app", "image": "nginx:bad"}]}},
        },
        "status": {},
    }


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> FakeCluster:
    fake = FakeCluster((PATH, deployment()))
    monkeypatch.setattr(live, "request", fake.request)
    return fake


@pytest.fixture(autouse=True)
def _no_background_checks(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    started: list[str] = []
    monkeypatch.setattr(verify.checker, "start", lambda fix_id, _registry: started.append(fix_id))
    yield started


def in_db[T](work: Callable[[Any], Awaitable[T]]) -> T:
    async def run() -> T:
        async with get_sessionmaker()() as session:
            result = await work(session)
            await session.commit()
            return result

    return asyncio.run(run())


def investigated(change: Change | None = IMAGE, namespace: str | None = "shop") -> str:
    """A finished investigation that found one incident on Deployment web."""
    diagnosis = Diagnosis(
        incident_id=REF,
        title="web: ImagePullBackOff",
        workload=REF,
        severity=Severity.CRITICAL,
        root_cause="bad tag",
        explanation="...",
        confidence=92,
        source="rules",
        change=change,
        problem="ImagePullBackOff",
    )
    report = DiagnosisReport(
        cluster_id=CLUSTER,
        namespace=namespace,
        healthy=False,
        diagnoses=[diagnosis],
        duration_seconds=0.1,
    )
    row = Investigation(
        cluster_id=CLUSTER,
        namespace=namespace,
        status=InvestigationStatus.COMPLETED,
        report=report.model_dump(mode="json"),
    )

    async def add(session: Any) -> str:
        session.add(row)
        await session.flush()
        return row.id

    return in_db(add)


@pytest.fixture
def editor(client: TestClient) -> TestClient:
    member(client, "ed", ["shop"], role="editor")
    client.put("/api/v1/settings/changes", json={"enabled": True})
    return sign_in(client, "ed", "ed-password")


def review(browser: TestClient, investigation: str, value: str | None = None) -> Any:
    body = {"incident_id": REF, **({"value": value} if value is not None else {})}
    return browser.post(f"/api/v1/investigations/{investigation}/fixes", json=body)


def apply(browser: TestClient, fix_id: str, **body: Any) -> Any:
    return browser.post(f"/api/v1/fixes/{fix_id}/apply", json=body)


def undo(browser: TestClient, fix_id: str, **body: Any) -> Any:
    return browser.post(f"/api/v1/fixes/{fix_id}/undo", json=body)


def recorded(action: str = "k8s.fix") -> list[tuple[str, bool, str]]:
    async def rows(session: Any) -> list[tuple[str, bool, str]]:
        found = await session.scalars(
            select(AuditEvent).where(AuditEvent.action == action).order_by(AuditEvent.id)
        )
        return [(e.username, e.ok, e.detail or "") for e in found]

    return in_db(rows)


def image(cluster: FakeCluster) -> str:
    containers = cluster.objects[PATH]["spec"]["template"]["spec"]["containers"]
    return str(containers[0]["image"])


def test_review_apply_and_undo(
    editor: TestClient, cluster: FakeCluster, _no_background_checks: list[str]
) -> None:
    investigation = investigated()
    offer = editor.get(
        f"/api/v1/investigations/{investigation}/fixes", params={"incident_id": REF}
    ).json()
    assert offer == {"available": True, "ask": None, "confirm_name": None, "fixes": []}

    seen = review(editor, investigation)
    assert seen.status_code == 200, seen.text
    body = seen.json()
    assert body["summary"] == "Set the image of container app from nginx:bad to nginx:1.27"
    assert "nginx:bad" in body["before"] and "nginx:1.27" in body["after"]
    assert cluster.writes == 0 and image(cluster) == "nginx:bad"
    assert recorded() == []  # nothing was changed and nothing was refused

    done = apply(editor, body["id"])
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "applied" and done.json()["verdict"] == "checking"
    assert done.json()["can_undo"] is True
    assert image(cluster) == "nginx:1.27" and cluster.writes == 1
    assert _no_background_checks == [body["id"]]
    assert recorded() == [("ed", True, body["summary"])]

    # The version moves on (status updates), the values do not: undo still fits.
    cluster.touch(PATH)
    back = undo(editor, body["id"])
    assert back.status_code == 200, back.text
    assert back.json()["status"] == "undone" and back.json()["undone_by"] == "ed"
    assert image(cluster) == "nginx:bad"
    assert recorded("k8s.fix.undo")[0][:2] == ("ed", True)
    assert undo(editor, body["id"]).status_code == 409


def test_viewers_other_projects_and_other_namespaces_are_refused_and_recorded(
    client: TestClient, editor: TestClient, cluster: FakeCluster
) -> None:
    investigation = investigated()
    fix_id = review(editor, investigation).json()["id"]

    member(client, "vera", ["shop"], role="viewer")  # the project's only member now
    viewer = sign_in(client, "vera", "vera-password")
    assert review(viewer, investigation).status_code == 403
    assert apply(viewer, fix_id).status_code == 403

    # "ed" is in no project any more: the investigation and the fix do not exist for them.
    assert review(editor, investigation).status_code == 404
    assert apply(editor, fix_id).status_code == 404

    # An editor, but of another namespace.
    project = client.get("/api/v1/projects").json()[0]
    vera = {"user_id": project["members"][0]["user_id"], "role": "editor"}
    scopes = [{"cluster_id": CLUSTER, "namespaces": ["billing"]}]
    body = {"name": "Shop", "scopes": scopes, "members": [vera]}
    assert client.put(f"/api/v1/projects/{project['id']}", json=body).status_code == 200
    assert review(viewer, investigation).status_code == 404
    assert apply(viewer, fix_id).status_code == 404

    assert cluster.writes == 0
    names = [(who, ok) for who, ok, _ in recorded()]
    assert names == [("vera", False)] * 2 + [("ed", False)] * 2 + [("vera", False)] * 2


def test_a_scan_of_one_namespace_never_offers_a_change_outside_it(
    client: TestClient, editor: TestClient, cluster: FakeCluster
) -> None:
    outside = IMAGE.model_copy(update={"target": Target(**{**WEB.model_dump(), "namespace": "x"})})
    refused_for = review(editor, investigated(outside))
    assert refused_for.status_code == 403  # an editor of "shop" only
    assert review(client, investigated(outside)).status_code == 422  # nor for an admin
    assert cluster.calls == []


def test_nothing_happens_while_changes_are_off(
    client: TestClient, editor: TestClient, cluster: FakeCluster
) -> None:
    investigation = investigated()
    fix_id = review(editor, investigation).json()["id"]
    client.put("/api/v1/settings/changes", json={"enabled": False})  # between review and apply
    for answer in (apply(editor, fix_id), review(editor, investigation), apply(client, fix_id)):
        assert answer.status_code == 403
    assert "turned off" in apply(editor, fix_id).json()["detail"]
    assert cluster.writes == 0
    assert all(not ok for _, ok, _ in recorded())


def test_api_tokens_never_apply(
    client: TestClient, editor: TestClient, cluster: FakeCluster
) -> None:
    investigation = investigated()
    fix_id = review(editor, investigation).json()["id"]
    program = with_token(client, new_token(editor)["token"])
    for answer in (
        review(program, investigation),
        apply(program, fix_id),
        undo(program, fix_id),
        program.post(f"/api/v1/fixes/{fix_id}/check"),
    ):
        assert answer.status_code == 403 and "read-only" in answer.json()["detail"]
    assert program.get(f"/api/v1/fixes/{fix_id}").status_code == 200  # looking is fine
    assert cluster.writes == 0
    assert recorded("auth.token.refused")  # at most one an hour per token (ADR 0018)


def test_a_review_belongs_to_one_person_and_works_once(
    client: TestClient, editor: TestClient, cluster: FakeCluster
) -> None:
    fix_id = review(editor, investigated()).json()["id"]
    assert apply(client, fix_id).status_code == 403  # not even an admin
    assert apply(editor, "11111111-2222-3333-4444-555555555555").status_code == 404
    assert apply(editor, fix_id).status_code == 200
    again = apply(editor, fix_id)
    assert again.status_code == 409 and "already used" in again.json()["detail"]
    assert cluster.writes == 1
    assert [ok for _, ok, _ in recorded()] == [False, True, False]


def test_a_browser_cannot_say_what_to_change(editor: TestClient, cluster: FakeCluster) -> None:
    investigation = investigated()
    extra = {
        "incident_id": REF,
        "change": {"type": "image", "image": "evil:1"},
        "ops": [{"op": "replace", "path": "/spec/replicas", "value": 0}],
    }
    seen = editor.post(f"/api/v1/investigations/{investigation}/fixes", json=extra).json()
    apply(editor, seen["id"], ops=extra["ops"], image="evil:1", value="evil")
    assert image(cluster) == "nginx:1.27"
    assert cluster.objects[PATH]["spec"]["replicas"] == 1
    # No value was asked for, and another incident has no fix.
    assert review(editor, investigation, "evil").status_code == 422
    other = editor.post(
        f"/api/v1/investigations/{investigation}/fixes", json={"incident_id": "Secret/shop/db"}
    )
    assert other.status_code == 404


def test_a_changed_review_in_the_database_is_not_applied(
    editor: TestClient, cluster: FakeCluster
) -> None:
    fix_id = review(editor, investigated()).json()["id"]

    async def tamper(session: Any) -> None:
        await session.execute(update(Fix).where(Fix.id == fix_id).values(data="gAAAA-not-ours"))

    in_db(tamper)
    assert apply(editor, fix_id).status_code == 409
    assert cluster.writes == 0


def test_an_old_review_is_not_applied(editor: TestClient, cluster: FakeCluster) -> None:
    investigation = investigated()
    fix_id = review(editor, investigation).json()["id"]

    async def age(session: Any) -> None:
        old = datetime.now(UTC) - timedelta(minutes=11)
        await session.execute(update(Fix).where(Fix.id == fix_id).values(created_at=old))

    in_db(age)
    late = apply(editor, fix_id)
    assert late.status_code == 409 and "too old" in late.json()["detail"]
    assert cluster.writes == 0
    review(editor, investigation)  # and the next review clears it away
    assert apply(editor, fix_id).status_code == 404


def test_an_object_that_changed_after_the_review(editor: TestClient, cluster: FakeCluster) -> None:
    investigation = investigated()
    fix_id = review(editor, investigation).json()["id"]
    cluster.touch(PATH)
    late = apply(editor, fix_id)
    assert late.status_code == 409 and "Review it again" in late.json()["detail"]
    assert image(cluster) == "nginx:bad"
    assert recorded()[-1][1] is False and "Failed" in recorded()[-1][2]
    assert review(editor, investigation).status_code == 200  # a new review sees the new version

    # Replaced by another object of the same name.
    fix_id = review(editor, investigation).json()["id"]
    cluster.objects[PATH]["metadata"]["uid"] = "u2"
    assert apply(editor, fix_id).status_code == 409
    del cluster.objects[PATH]
    assert review(editor, investigation).status_code == 409


def test_an_object_that_no_longer_matches_the_diagnosis(
    editor: TestClient, cluster: FakeCluster
) -> None:
    containers = cluster.objects[PATH]["spec"]["template"]["spec"]["containers"]
    containers[0]["image"] = "nginx:1.26"  # someone else fixed it
    stale = review(editor, investigated())
    assert stale.status_code == 409 and "Investigate again" in stale.json()["detail"]


def test_two_people_apply_at_once(
    client: TestClient, editor: TestClient, cluster: FakeCluster
) -> None:
    investigation = investigated()
    first = review(editor, investigation).json()["id"]
    second = review(client, investigation).json()["id"]  # the admin
    assert apply(client, second).status_code == 200
    assert apply(editor, first).status_code == 409
    assert cluster.writes == 2  # both were sent, and the API server took one
    assert image(cluster) == "nginx:1.27"


def test_one_review_sent_twice_at_the_same_moment(editor: TestClient, cluster: FakeCluster) -> None:
    fix_id = review(editor, investigated()).json()["id"]
    cluster.before = lambda dry: time.sleep(0.2)
    codes: list[int] = []
    threads = [
        threading.Thread(target=lambda: codes.append(apply(editor, fix_id).status_code))
        for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(codes) == [200, 409, 409, 409]
    assert cluster.writes == 1


def test_an_admission_webhook_refuses_the_dry_run(editor: TestClient, cluster: FakeCluster) -> None:
    def deny(_dry: bool) -> None:
        raise refused(403, 'admission webhook "policy.example" denied the request: no nginx')

    cluster.before = deny
    answer = review(editor, investigated())
    assert answer.status_code == 422
    assert "admission policy" in answer.json()["detail"] and "no nginx" in answer.json()["detail"]
    assert cluster.writes == 0 and recorded()[0][1] is False


def test_a_webhook_that_sets_the_field_back_or_adds_to_it(
    editor: TestClient, cluster: FakeCluster
) -> None:
    def pin(obj: dict[str, Any]) -> None:
        obj["spec"]["template"]["spec"]["containers"][0]["image"] = "mirror/nginx:9"

    cluster.mutate = pin
    answer = review(editor, investigated())
    assert answer.status_code == 422 and "would not keep" in answer.json()["detail"]

    cluster.mutate = lambda obj: obj["metadata"]["labels"].update(team="shop")
    seen = review(editor, investigated()).json()
    assert "team: shop" in seen["after"]
    assert any("webhook" in w for w in seen["warnings"])

    # A webhook that behaves differently for the real change is reported, not hidden.
    cluster.mutate = lambda obj: obj["metadata"]["labels"].update(team="other")
    done = apply(editor, seen["id"]).json()
    assert done["status"] == "applied" and "other than the review" in done["detail"]


def test_missing_cluster_permissions_say_what_to_do(
    editor: TestClient, cluster: FakeCluster
) -> None:
    def forbid(_dry: bool) -> None:
        raise refused(403, 'deployments.apps "web" is forbidden: User cannot patch')

    cluster.before = forbid
    answer = review(editor, investigated())
    assert answer.status_code == 502 and "changes role" in answer.json()["detail"]


def test_the_cluster_fails_before_the_change_arrives(
    editor: TestClient, cluster: FakeCluster
) -> None:
    fix_id = review(editor, investigated()).json()["id"]

    def drop(dry: bool) -> None:
        if not dry:
            raise TimeoutError

    cluster.before = drop
    answer = apply(editor, fix_id)
    assert answer.status_code == 502 and "unchanged" in answer.json()["detail"]
    assert editor.get(f"/api/v1/fixes/{fix_id}").json()["status"] == "failed"
    assert recorded()[-1][1] is False


def test_the_cluster_fails_after_the_change_arrived(
    editor: TestClient, cluster: FakeCluster
) -> None:
    fix_id = review(editor, investigated()).json()["id"]

    def drop(dry: bool) -> None:
        if not dry:
            raise refused(504, "timeout")

    cluster.after = drop
    answer = apply(editor, fix_id)
    assert answer.status_code == 200 and "did not answer in time" in answer.json()["detail"]
    assert image(cluster) == "nginx:1.27" and recorded()[-1][1] is True
    # The same on the way back.
    assert undo(editor, fix_id).json()["status"] == "undone"
    assert image(cluster) == "nginx:bad"


def test_the_cluster_goes_away_halfway(
    editor: TestClient,
    cluster: FakeCluster,
    monkeypatch: pytest.MonkeyPatch,
    _no_background_checks: list[str],
) -> None:
    fix_id = review(editor, investigated()).json()["id"]

    def gone(*_: Any, **__: Any) -> Any:
        raise ConnectionResetError

    monkeypatch.setattr(live, "request", gone)
    answer = apply(editor, fix_id)
    assert answer.status_code == 502 and "may have been made" in answer.json()["detail"]
    assert editor.get(f"/api/v1/fixes/{fix_id}").json()["status"] == "unknown"
    assert recorded()[-1][1] is False and "Unknown result" in recorded()[-1][2]
    assert editor.post(f"/api/v1/fixes/{fix_id}/check").status_code == 502

    # Back again: the change had not arrived.
    monkeypatch.setattr(live, "request", cluster.request)
    looked = editor.post(f"/api/v1/fixes/{fix_id}/check").json()
    assert looked["status"] == "failed" and "not made" in looked["detail"]
    assert _no_background_checks == []


def test_undo_refuses_to_overwrite_a_later_change(editor: TestClient, cluster: FakeCluster) -> None:
    fix_id = review(editor, investigated()).json()["id"]
    apply(editor, fix_id)
    containers = cluster.objects[PATH]["spec"]["template"]["spec"]["containers"]
    containers[0]["image"] = "nginx:1.28"
    answer = undo(editor, fix_id)
    assert answer.status_code == 409 and "changed again" in answer.json()["detail"]
    assert image(cluster) == "nginx:1.28"
    assert recorded("k8s.fix.undo")[-1][1] is False
    assert editor.get(f"/api/v1/fixes/{fix_id}").json()["status"] == "applied"


def test_undo_has_the_same_checks(
    client: TestClient, editor: TestClient, cluster: FakeCluster
) -> None:
    fix_id = review(editor, investigated()).json()["id"]
    apply(editor, fix_id)
    client.put("/api/v1/settings/changes", json={"enabled": False})
    assert undo(editor, fix_id).status_code == 403
    client.put("/api/v1/settings/changes", json={"enabled": True})
    member(client, "vera", ["shop"], role="viewer")
    assert undo(sign_in(client, "vera", "vera-password"), fix_id).status_code == 403
    assert undo(editor, fix_id).status_code == 404  # "ed" left the project
    assert image(cluster) == "nginx:1.27"
    assert undo(client, fix_id).status_code == 200  # another editor or an admin may


def test_production_asks_for_the_clusters_name(
    client: TestClient, editor: TestClient, cluster: FakeCluster
) -> None:
    labels = [{"name": "production", "color": "red"}]
    saved = client.put(
        "/api/v1/settings/clusters/meta", json={"cluster_id": CLUSTER, "labels": labels}
    )
    assert saved.status_code == 200, saved.text
    seen = review(editor, investigated()).json()
    name = seen["confirm_name"]
    assert name
    for confirm in ({}, {"confirm": "wrong"}):
        assert apply(editor, seen["id"], **confirm).status_code == 422
    assert cluster.writes == 0
    assert apply(editor, seen["id"], confirm=name).status_code == 200  # still the same review
    assert undo(editor, seen["id"]).status_code == 422
    assert undo(editor, seen["id"], confirm=name).status_code == 200


def test_a_typed_value_is_applied_and_kept_out_of_everything_else(
    editor: TestClient, cluster: FakeCluster
) -> None:
    investigation = investigated(ENV)
    ask = editor.get(
        f"/api/v1/investigations/{investigation}/fixes", params={"incident_id": REF}
    ).json()["ask"]
    assert ask["secret"] is True and "DATABASE_URL" in ask["label"]
    assert review(editor, investigation).status_code == 422
    assert review(editor, investigation, "<database-url>").status_code == 422

    seen = review(editor, investigation, SECRET)
    assert "hunter22" not in seen.text and live.TYPED in seen.json()["after"]

    async def stored(session: Any) -> list[str]:
        rows = (await session.scalars(select(Fix))).all()
        return [f"{f.summary} {f.data} {f.detail}" for f in rows]

    assert all("hunter22" not in row for row in in_db(stored))
    done = apply(editor, seen.json()["id"])
    assert "hunter22" not in done.text
    containers = cluster.objects[PATH]["spec"]["template"]["spec"]["containers"]
    assert containers[0]["env"] == [{"name": "DATABASE_URL", "value": SECRET}]
    assert undo(editor, seen.json()["id"]).status_code == 200
    now = cluster.objects[PATH]["spec"]["template"]["spec"]["containers"][0]
    assert not now.get("env")
    assert all("hunter22" not in detail for _, _, detail in recorded())


def test_a_refusal_that_quotes_the_typed_value(editor: TestClient, cluster: FakeCluster) -> None:
    def quote(_dry: bool) -> None:
        raise refused(422, f'env[0].value: Invalid value: "{SECRET}": not allowed here')

    cluster.before = quote
    answer = review(editor, investigated(ENV), SECRET)
    assert answer.status_code == 422
    assert "not allowed here" in answer.json()["detail"] and "hunter22" not in answer.text
    assert recorded() == [("ed", False, "Refused in review: The cluster refused this change (422)")]


def test_an_incident_without_a_typed_fix_is_not_offered(
    editor: TestClient, cluster: FakeCluster
) -> None:
    investigation = investigated(None)
    params = {"incident_id": REF}
    offer = editor.get(f"/api/v1/investigations/{investigation}/fixes", params=params).json()
    assert offer["available"] is False
    assert review(editor, investigation).status_code == 422
    assert cluster.calls == []


def test_helm_managed_objects_say_so(editor: TestClient, cluster: FakeCluster) -> None:
    meta = cluster.objects[PATH]["metadata"]
    meta["annotations"] = {"meta.helm.sh/release-name": "shop"}
    seen = review(editor, investigated()).json()
    assert [o["tool"] for o in seen["owners"]] == ["Helm"]


def test_a_restart_in_the_middle_is_reported(editor: TestClient, cluster: FakeCluster) -> None:
    investigation = investigated()
    halfway = review(editor, investigation).json()["id"]
    checking = review(editor, investigation).json()["id"]
    apply(editor, checking)

    async def stop(session: Any) -> None:
        await session.execute(update(Fix).where(Fix.id == halfway).values(status="applying"))
        await session.commit()
        await service.fail_interrupted(session)

    in_db(stop)
    assert editor.get(f"/api/v1/fixes/{halfway}").json()["status"] == "unknown"
    assert editor.get(f"/api/v1/fixes/{checking}").json()["verdict"] == "unknown"
    assert "restarted" in recorded()[-1][2] and recorded()[-1][1] is False


# Did it work?

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
DATA = service.FixData(
    target=WEB,
    problem="ImagePullBackOff",
    workload=REF,
    path=PATH,
    uid="u1",
    version="1",
    edits=[],
    ops=[],
    expected={},
    written_at=NOW.isoformat(),
)


def pod(name: str, age: int, broken: str | None) -> PodSnapshot:
    """``age``: seconds after the change (negative: before it)."""
    container = ContainerSnapshot(
        name="app",
        image="nginx:x",
        ready=broken is None,
        state="waiting" if broken else "running",
        reason=broken,
        message="manifest unknown: not found" if broken else None,
    )
    return PodSnapshot(
        ref=f"Pod/shop/{name}",
        name=name,
        namespace="shop",
        phase="Pending" if broken else "Running",
        owner="ReplicaSet/web-abc",
        labels={"pod-template-hash": "abc"},
        containers=[container],
        created_at=NOW + timedelta(seconds=age),
        unhealthy=broken is not None,
    )


def seen(*pods: PodSnapshot, gaps: list[str] | None = None, done: bool = True) -> Look:
    bundle = EvidenceBundle(
        scope=Scope(cluster_id=CLUSTER, namespace="shop"),
        collected_at=NOW,
        pods=list(pods),
        gaps=[Gap(collector=g, error="x") for g in gaps or []],
    )
    return look(DATA, bundle, Rollout(done))


def test_what_one_look_says() -> None:
    old, new = pod("a", -60, "ImagePullBackOff"), pod("b", 1, "ImagePullBackOff")
    assert seen(pod("b", 1, None)).state == "quiet" and seen(pod("b", 1, None)).counts
    assert seen(pod("b", 1, None), old).state == "quiet"  # the old pod is shutting down
    assert not seen(old, done=False).counts  # it says nothing about the change yet
    assert seen(old, new, done=False).state == "same"  # the new pod has the same problem
    assert seen(pod("b", 1, "CreateContainerConfigError")).state == "other"
    assert not seen(pod("b", 1, None), gaps=["pods"]).counts
    assert seen(pod("b", 1, None), gaps=["nodes"]).counts


def test_rollout_from_the_workloads_status() -> None:
    def state(kind: str = "Deployment", spec: Any = None, **status: Any) -> Rollout:
        obj = {"metadata": {"generation": 2}, "spec": {"replicas": 2, **(spec or {})}}
        return rollout(kind, {**obj, "status": {"observedGeneration": 2, **status}})

    ready = {"replicas": 2, "updatedReplicas": 2, "availableReplicas": 2}
    assert state(**ready).done
    assert not state(**{**ready, "observedGeneration": 1}).done  # the controller has not looked
    assert not state(**{**ready, "replicas": 3}).done  # an old pod is still there
    assert state(spec={"paused": True}, **ready).never
    assert state(spec={"replicas": 0}).never
    on_delete = {"updateStrategy": {"type": "OnDelete"}}
    assert state("StatefulSet", spec=on_delete, **ready).never
    counts = {"desiredNumberScheduled": 3, "updatedNumberScheduled": 3, "numberAvailable": 3}
    assert state("DaemonSet", **counts).done
    assert rollout("Service", {"metadata": {}, "spec": {}}).done


async def _watched(
    monkeypatch: pytest.MonkeyPatch,
    cluster: FakeCluster,
    looks: list[Look],
    watch_for: float = 60,  # never reached, however slow the machine is
    **data: Any,
) -> Any:
    monkeypatch.setattr(verify, "POLL", 0.01)
    monkeypatch.setattr(verify, "QUIET_FOR", 0.03)
    monkeypatch.setattr(verify, "STUBBORN_FOR", 0.03)
    monkeypatch.setattr(verify, "WATCH_FOR", watch_for)
    rounds = iter(looks)

    async def collect(*_: Any) -> EvidenceBundle:
        return EvidenceBundle(scope=Scope(cluster_id=CLUSTER), collected_at=NOW)

    last = looks[-1]
    monkeypatch.setattr(verify, "collect_evidence", collect)
    monkeypatch.setattr(verify, "look", lambda *_: next(rounds, last))

    async def going() -> bool:
        return False

    return await verify.watch(None, CLUSTER, DATA.model_copy(update=data), going)  # type: ignore[arg-type]


async def test_verdicts(monkeypatch: pytest.MonkeyPatch, cluster: FakeCluster) -> None:
    quiet, same = Look("quiet", "", True), Look("same", "still bad", True)
    waiting = Look("quiet", "", False)
    assert (await _watched(monkeypatch, cluster, [waiting, quiet])).verdict == "fixed"
    # Healthy for a moment, then it crashes again: not fixed.
    flaps = await _watched(monkeypatch, cluster, [quiet, quiet, same])
    assert (flaps.verdict, flaps.detail) == ("failing", "still bad")
    assert (await _watched(monkeypatch, cluster, [waiting], 0.3)).verdict == "unknown"
    other = await _watched(monkeypatch, cluster, [Look("other", "worse", True)])
    assert other.verdict == "other"

    # Helm or Argo CD put the old value back.
    edits = [service.plan.Edit(at=["spec", "replicas"], before=1, after=3)]
    reverted = await _watched(monkeypatch, cluster, [quiet], edits=edits)
    assert reverted.verdict == "other" and "changed the value back" in reverted.detail

    del cluster.objects[PATH]
    assert (await _watched(monkeypatch, cluster, [quiet])).verdict == "unknown"


def test_the_check_is_stored_and_can_run_again(
    editor: TestClient, cluster: FakeCluster, _no_background_checks: list[str]
) -> None:
    fix_id = review(editor, investigated()).json()["id"]
    apply(editor, fix_id)
    assert editor.post(f"/api/v1/fixes/{fix_id}/check").json()["verdict"] == "checking"
    assert _no_background_checks == [fix_id]  # one check at a time

    async def conclude(session: Any) -> None:
        await session.execute(update(Fix).where(Fix.id == fix_id).values(verdict="unknown"))

    in_db(conclude)
    editor.post(f"/api/v1/fixes/{fix_id}/check")
    assert _no_background_checks == [fix_id, fix_id]


def test_a_memory_limit_written_another_way_still_fits(
    editor: TestClient, cluster: FakeCluster
) -> None:
    """The API server may store 1024Mi as 1Gi: undo compares amounts, not text."""
    containers = cluster.objects[PATH]["spec"]["template"]["spec"]["containers"]
    containers[0]["resources"] = {"limits": {"memory": "512Mi"}}

    def canonical(obj: dict[str, Any]) -> None:
        limits = obj["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]
        limits["memory"] = {"1024Mi": "1Gi"}.get(limits["memory"], limits["memory"])

    cluster.mutate = canonical
    change = SetResource(
        target=WEB,
        container="app",
        section="limits",
        resource="memory",
        was="512Mi",
        value="1024Mi",
    )
    body = review(editor, investigated(change)).json()
    assert not any("webhook" in w for w in body["warnings"])
    assert apply(editor, body["id"]).json()["detail"] is None
    assert undo(editor, body["id"]).status_code == 200
