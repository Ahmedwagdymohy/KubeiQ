"""What ended an incident: "fixed by" only when everything points at one change, otherwise what
changed before it was gone, or that nobody knows. A wrong claim here sends people the wrong way."""

import asyncio
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from kubernetes.client import ApiClient

from kubeiq.changes.service import ChangeFinder
from kubeiq.collectors.models import (
    Condition,
    ContainerSnapshot,
    EvidenceBundle,
    Gap,
    PodSnapshot,
    ServiceSnapshot,
    WorkloadSnapshot,
)
from kubeiq.db.models import AuditEvent
from kubeiq.db.session import get_sessionmaker
from kubeiq.detectors.models import Certainty, Finding, Incident, Severity
from kubeiq.memory.fixes import Resolution, resolve
from tests.test_changes import (
    NEXT,
    SECRET,
    WEB,
    Cluster,
    ago,
    bundle,
    configmap,
    iso,
    kube,
    pod,
    record,
    replicaset,
    template,
    workload,
)

__all__ = ["kube"]
EVERY = timedelta(minutes=5)


def limits(memory: str, image: str = "shop/web:1.5.0", **env: str) -> dict[str, Any]:
    tpl = template(image, **env)
    tpl["spec"]["containers"][0]["resources"]["limits"]["memory"] = memory
    return tpl


def incident(
    kind: str = "OOMKilled", cause: str | None = "Memory limit 256Mi is too low", ref: str = WEB
) -> Incident:
    root = Finding(
        detector="memory",
        type=kind,
        severity=Severity.CRITICAL,
        resource=ref,
        summary=cause or kind,
        cause=cause,
        certainty=Certainty.HIGH,
        details={"container": "app"},
    )
    return Incident(
        id="i1", title=f"web: {kind}", workload=ref, severity=Severity.CRITICAL, root=root
    )


def running(revision: str, since: datetime, **kw: Any) -> PodSnapshot:
    c = ContainerSnapshot(name="app", image="shop/web:1.5.0", state="running", started_at=since)
    name = f"web-{revision}-fghij"
    return pod(
        revision,
        ref=f"Pod/shop/{name}",
        name=name,
        containers=[c],
        created_at=since,
        unhealthy=False,
        **kw,
    )


def up(minutes: float, **kw: Any) -> WorkloadSnapshot:
    w = workload(**kw)
    w.ready = w.available = w.updated = w.desired
    w.conditions = [Condition(type="Available", status="True", since=ago(minutes))]
    return w


def healthy(revision: str = "r3", since: float = 3, **kw: Any) -> EvidenceBundle:
    defaults: dict[str, Any] = {
        "workloads": [up(since)],
        "pods": [running(revision, ago(since))],
        "events": [],
    }
    return bundle(**(defaults | kw))


def history(kube: Cluster, *later: tuple[float, dict[str, Any]]) -> None:
    """Broken since 1.5.0 came an hour ago, then these rollouts, minutes ago."""
    kube.replicasets = [
        replicaset(1, template(), ago(600)),
        replicaset(2, template("shop/web:1.5.0"), ago(60)),
        *(replicaset(3 + i, tpl, ago(at)) for i, (at, tpl) in enumerate(later)),
    ]


def end(
    now: EvidenceBundle, what: Incident | None = None, start: float = 58, last_seen: float = 5
) -> Resolution:
    what = what or incident()

    async def run() -> Resolution:
        finder = ChangeFinder(now.scope.cluster_id)
        await finder.find(ApiClient(), now, [])
        since = (await finder.since([(what, ago(start))])).get(what.id)
        return resolve(what, since, now, ago(start), ago(last_seen), ago(0), EVERY)

    return asyncio.run(run())


def write(action: str, target: str, minutes: float, detail: str | None = None, **kw: Any) -> None:
    """Something done through KubeiQ, in the activity log."""

    async def run() -> None:
        async with get_sessionmaker()() as session:
            row = {
                "username": "sara",
                "action": action,
                "target": target,
                "cluster_id": "t",
                "namespace": "shop",
                "detail": detail,
                "ok": True,
                "created_at": ago(minutes),
            }
            session.add(AuditEvent(**(row | kw)))
            await session.commit()

    asyncio.run(run())


def test_the_change_that_can_fix_it_and_runs_now_is_the_fix(
    client: TestClient, kube: Cluster
) -> None:
    history(kube, (4, limits("512Mi")))
    result = end(healthy())
    assert result.outcome == "fixed"
    (step,) = result.steps
    assert step.how == "raising the memory limit to 512Mi" and step.fixed_it
    assert step.title == "The memory limit of app went from 256Mi to 512Mi"


@pytest.mark.parametrize(
    "case",
    [
        "two at once",
        "restart",
        "never got it",
        "over before",
        "still failing after it",
        "long before",
        "made it worse",
    ],
)
def test_no_claim_without_all_the_evidence(client: TestClient, kube: Cluster, case: str) -> None:
    now, start = healthy(), 58.0
    if case == "two at once":
        history(kube, (9, limits("512Mi")), (4, limits("1Gi")))
        now = healthy("r4")
    elif case == "restart":
        tpl = template("shop/web:1.5.0")
        tpl["metadata"]["annotations"] = {"kubectl.kubernetes.io/restartedAt": "x"}
        history(kube, (4, tpl))
    elif case == "never got it":
        history(kube, (4, limits("512Mi")))
        now = healthy("new", 50)
    elif case == "over before":
        history(kube, (2, limits("512Mi")))
        now = healthy(since=1, workloads=[up(4)])
    elif case == "still failing after it":
        history(kube, (40, limits("512Mi")))
        now = healthy(since=39)
    elif case == "long before":
        history(kube, (180, limits("512Mi")))
        kube.replicasets[1]["metadata"]["creationTimestamp"] = iso(ago(240))
        now, start = healthy(since=179), 239
    else:
        history(kube, (4, limits("128Mi")))
    result = end(now, start=start)
    assert result.outcome == "changed"
    assert result.steps and not any(s.fixed_it for s in result.steps)


def test_what_came_before_the_problem_did_not_end_it(client: TestClient, kube: Cluster) -> None:
    history(kube)
    result = end(healthy("new", 50))
    assert (result.outcome, result.steps) == ("unknown", [])


def test_a_configmap_edit_the_new_pods_read(client: TestClient, kube: Cluster) -> None:
    history(kube)
    kube.configmaps = [configmap({"MODE": "wrong"})]
    record(healthy("new").model_copy(update={"collected_at": ago(5)}))
    kube.configmaps = [configmap({"MODE": "right"}, 2, edited=ago(4))]
    record(healthy("new"))
    result = end(healthy("new"), incident("CrashLoopBackOff", "ConfigMap web-config: MODE is bad"))
    assert result.outcome == "fixed"
    assert result.steps[0].how == "changing key MODE in ConfigMap web-config"


def test_a_secret_is_recognised_from_the_audit_log(client: TestClient, kube: Cluster) -> None:
    history(kube)
    write("k8s.edit", "secrets/db", 4)
    write("k8s.edit", "secrets/unrelated", 4)
    write("k8s.exec", "pods/web-new-abcde", 4)
    what = incident("CrashLoopBackOff", "Secret db is missing key 'password'")
    result = end(healthy("new"), what)
    assert result.outcome == "fixed"
    assert [(s.how, s.by) for s in result.steps] == [("editing Secret db", "sara")]


@pytest.mark.parametrize(
    ("action", "target"),
    [
        ("k8s.edit", "deployments/web"),
        ("k8s.edit", "deployment/web"),
        ("k8s.fix", "deployments/web"),
    ],
)
def test_a_change_made_in_kubeiq_names_the_person(
    client: TestClient, kube: Cluster, action: str, target: str
) -> None:
    history(kube, (4, limits("512Mi")))
    write(action, target, 4, "Set the memory limit of container app to 512Mi (now 256Mi)")
    result = end(healthy())
    assert result.outcome == "fixed"
    assert [(s.how, s.by) for s in result.steps] == [("raising the memory limit to 512Mi", "sara")]


def test_apply_fix_signs_its_writes_and_somebody_elses_are_not_credited(
    client: TestClient, kube: Cluster
) -> None:
    for manager, by in (("kubeiq-apply-fix", "sara"), ("argocd-controller", None)):
        history(kube, (4, limits("512Mi")))
        if by:
            write("k8s.fix", "deployments/web", 4)
        w = up(3, tpl=limits("512Mi"), written=ago(4), manager=manager)
        assert end(healthy(workloads=[w])).steps[0].by == by


def service_broken() -> tuple[EvidenceBundle, Incident]:
    ref = "Service/shop/web"
    s = ServiceSnapshot(ref=ref, name="web", namespace="shop", type="ClusterIP")
    return healthy("new", 50, services=[s]), incident("NoReadyEndpoints", "Wrong selector", ref)


def test_a_fix_applied_to_a_service_is_said_in_its_own_words(
    client: TestClient, kube: Cluster
) -> None:
    history(kube)
    now, what = service_broken()
    write("k8s.fix", "services/web", 4, "Set the selector of the Service to app=web (now app=wbe)")
    result = end(now, what)
    assert result.outcome == "fixed" and result.steps[0].by == "sara"
    assert result.steps[0].how == (
        "applying a fix to Service web (set the selector of the Service to app=web)"
    )


def test_an_undone_fix_fixed_nothing(client: TestClient, kube: Cluster) -> None:
    history(kube)
    now, what = service_broken()
    write("k8s.fix", "services/web", 30, "Set the port to 80 (now 8080)")
    write("k8s.fix.undo", "services/web", 4)
    assert (end(now, what).outcome, end(now, what).steps) == ("unknown", [])

    write("k8s.fix", "services/web", 3, "Set the port to 81 (now 8080)")  # the next one stood
    result = end(now, what)
    assert result.outcome == "fixed" and len(result.steps) == 1 and "81" in result.steps[0].how


def test_an_undone_fix_of_a_workload_fixed_nothing(client: TestClient, kube: Cluster) -> None:
    history(kube, (30, limits("512Mi")))
    # Undoing brings the earlier revision back, dated by the write.
    kube.replicasets[1]["metadata"]["annotations"]["deployment.kubernetes.io/revision"] = "4"
    write("k8s.fix", "deployments/web", 30)
    write("k8s.fix.undo", "deployments/web", 4)
    w = up(3, tpl=template("shop/web:1.5.0"), written=ago(4), manager="kubeiq-apply-fix")
    result = end(healthy("new", workloads=[w]))
    assert result.outcome == "unknown" and not result.steps


def test_undoing_a_fix_that_broke_it_does_fix_it(client: TestClient, kube: Cluster) -> None:
    history(kube)
    now, what = service_broken()
    write("k8s.fix", "services/web", 59)
    write("k8s.fix.undo", "services/web", 4)
    result = end(now, what)
    assert result.outcome == "fixed" and result.steps[0].how == "undoing a fix on Service web"


def test_a_change_that_was_refused_is_no_change(client: TestClient, kube: Cluster) -> None:
    history(kube)
    write("k8s.edit", "secrets/db", 4, ok=False)
    write("k8s.fix", "services/web", 4, ok=False)
    write("k8s.fix.undo", "services/web", 3, ok=False)
    now, what = service_broken()
    assert end(now, what).outcome == "unknown"
    assert end(healthy("new"), incident("X", "Secret db is missing")).outcome == "unknown"


def test_a_workload_that_is_gone_was_not_fixed(client: TestClient, kube: Cluster) -> None:
    history(kube)
    write("k8s.delete", "deployments/web", 4)
    result = end(bundle(workloads=[], pods=[], events=[]))
    assert result.outcome == "removed"
    assert (result.steps[0].title, result.steps[0].by) == ("Deployment web was removed", "sara")
    asleep = end(healthy(workloads=[up(3, replicas=0)], pods=[]))
    assert (asleep.outcome, asleep.steps[0].title) == ("removed", "Deployment web was scaled to 0")
    blind = bundle(workloads=[], pods=[], events=[], gaps=[Gap(collector="workloads", error="x")])
    assert end(blind).outcome != "removed"


def test_no_secret_value_reaches_a_memory(client: TestClient, kube: Cluster) -> None:
    kube.replicasets = [
        replicaset(2, template(DB_PASSWORD=SECRET), ago(60)),
        replicaset(3, template(DB_PASSWORD=NEXT), ago(4)),
    ]
    result = end(healthy(), incident("CrashLoopBackOff", "DB_PASSWORD is wrong"))
    kept = str([s.model_dump() for s in result.steps])
    assert result.steps[0].how == "changing DB_PASSWORD"
    assert SECRET not in kept and NEXT not in kept


def test_looking_back_never_breaks_the_scan(
    client: TestClient, kube: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any) -> None:
        raise RuntimeError("no")

    monkeypatch.setattr("kubeiq.changes.service._from_cluster", broken)
    history(kube, (4, limits("512Mi")))
    assert end(healthy()).outcome == "unknown"
