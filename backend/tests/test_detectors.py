from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from kubeiq.agent.diagnosis import AgentAnswer, Diagnosis, from_agent, from_rules
from kubeiq.collectors.models import (
    Condition,
    ContainerSnapshot,
    EventRecord,
    EvidenceBundle,
    JobSnapshot,
    LogExcerpt,
    PodSnapshot,
    Probe,
    Scope,
    ServiceSnapshot,
    WorkloadSnapshot,
)
from kubeiq.detectors.changes import SetProbePort
from kubeiq.detectors.correlate import correlate
from kubeiq.detectors.helpers import workload_of
from kubeiq.detectors.models import Certainty, Finding, Severity
from kubeiq.detectors.patterns import match_logs
from kubeiq.detectors.registry import run_detectors

NOW = datetime(2026, 10, 22, 12, 0, tzinfo=UTC)


def pod(name: str = "payment-7f9c-abcde", app: str = "payment", **kw: Any) -> PodSnapshot:
    defaults: dict[str, Any] = {
        "ref": f"Pod/shop/{name}",
        "name": name,
        "namespace": "shop",
        "phase": "Running",
        "owner": f"ReplicaSet/{app}-7f9c",
        "labels": {"app": app, "pod-template-hash": "7f9c"},
        "unhealthy": True,
    }
    return PodSnapshot(**(defaults | kw))


def container(**kw: Any) -> ContainerSnapshot:
    return ContainerSnapshot(**({"name": "app", "image": "shop/app:1.0"} | kw))


def event(involved: str, reason: str, message: str) -> EventRecord:
    return EventRecord(
        ref=f"Event/shop/{reason}",
        type="Warning",
        reason=reason,
        message=message,
        involved=involved,
    )


def bundle(**kw: Any) -> EvidenceBundle:
    return EvidenceBundle(scope=Scope(cluster_id="kubeconfig:test"), collected_at=NOW, **kw)


def only_incident(b: EvidenceBundle) -> Any:
    incidents = correlate(run_detectors(b))
    assert len(incidents) == 1, [i.title for i in incidents]
    return incidents[0]


def test_workload_of_maps_replicaset_to_deployment() -> None:
    assert workload_of(pod()) == "Deployment/shop/payment"


def test_crashloop_missing_env_from_previous_logs() -> None:
    p = pod(
        containers=[
            container(
                state="waiting",
                reason="CrashLoopBackOff",
                restart_count=5,
                last_exit_code=1,
                last_reason="Error",
            )
        ]
    )
    logs = LogExcerpt(
        ref=f"{p.ref}/app",
        pod=p.ref,
        container="app",
        previous=True,
        lines=["starting", "FATAL: required environment variable DATABASE_URL is not set"],
    )
    incident = only_incident(bundle(pods=[p], logs=[logs]))

    assert incident.root.type == "CrashLoopBackOff"
    assert incident.root.cause == "Environment variable DATABASE_URL is missing"
    assert incident.root.certainty is Certainty.HIGH
    assert incident.root.commands[0].startswith("kubectl set env deployment/payment DATABASE_URL")
    assert not incident.needs_ai


def _restarted(up: timedelta, **kw: Any) -> ContainerSnapshot:
    """A container whose last run crashed after one second, running again for `up`."""
    started = NOW - up
    defaults: dict[str, Any] = {
        "state": "running",
        "ready": True,
        "restart_count": 2,
        "last_exit_code": 1,
        "last_reason": "Error",
        "started_at": started,
        "last_finished_at": started - timedelta(seconds=20),
        "last_started_at": started - timedelta(seconds=21),
    }
    return container(**(defaults | kw))


def _backed_off(p: PodSnapshot, name: str = "app") -> EventRecord:
    message = f"Back-off restarting failed container {name} in pod {p.name}_shop(c626)"
    return event(p.ref, "BackOff", message)


def test_a_crash_loop_is_explained_while_its_container_runs_between_two_crashes() -> None:
    p = pod(containers=[_restarted(timedelta(seconds=1))])
    logs = LogExcerpt(
        ref=f"{p.ref}/app",
        pod=p.ref,
        container="app",
        previous=True,
        lines=["starting", "FATAL: required environment variable DATABASE_URL is not set"],
    )
    incident = only_incident(bundle(pods=[p], logs=[logs], events=[_backed_off(p)]))

    assert incident.root.type == "CrashLoopBackOff"
    assert incident.root.cause == "Environment variable DATABASE_URL is missing"
    assert incident.severity is Severity.CRITICAL
    assert not incident.needs_ai


@pytest.mark.parametrize(
    ("up", "changes", "backed_off"),
    [
        (timedelta(minutes=5), {}, "app"),  # it recovered
        (timedelta(minutes=5), {"ready": False}, "app"),  # up for long, but not ready
        (timedelta(seconds=1), {"last_exit_code": 0}, "app"),  # it did not fail
        (timedelta(seconds=1), {"last_exit_code": 137}, "app"),  # killed: probes, memory
        (timedelta(seconds=1), {}, "sidecar"),  # another container is the one in a loop
        (timedelta(seconds=1), {"restart_count": 1}, None),  # one crash is not a loop
    ],
)
def test_a_running_container_is_not_called_a_crash_loop_without_proof(
    up: timedelta, changes: dict[str, Any], backed_off: str | None
) -> None:
    p = pod(containers=[_restarted(up, **changes)])
    events = [_backed_off(p, backed_off)] if backed_off else []
    found = run_detectors(bundle(pods=[p], events=events))
    assert "CrashLoopBackOff" not in {f.type for f in found}


def test_crashloop_without_known_pattern_needs_ai() -> None:
    p = pod(
        containers=[
            container(state="waiting", reason="CrashLoopBackOff", restart_count=3, last_exit_code=2)
        ]
    )
    incident = only_incident(bundle(pods=[p]))
    assert incident.root.cause is None
    assert incident.needs_ai


def test_oom_uses_memory_limit() -> None:
    p = pod(
        containers=[
            container(
                state="running", restart_count=4, last_reason="OOMKilled", limits={"memory": "64Mi"}
            )
        ]
    )
    incident = only_incident(bundle(pods=[p]))
    assert incident.root.type == "OOMKilled"
    assert incident.root.cause == "Memory limit 64Mi is too low (container OOMKilled)"
    assert "--limits=memory=256Mi" in incident.root.commands[0]


def test_image_pull_wrong_tag_vs_auth() -> None:
    def run(message: str) -> Any:
        p = pod(
            containers=[container(state="waiting", reason="ImagePullBackOff", image="nginx:9.9")]
        )
        return only_incident(bundle(pods=[p], events=[event(p.ref, "Failed", message)])).root

    assert "not found in the registry" in (run("manifest unknown: manifest unknown").cause or "")
    assert "pull secret" in (run("pull access denied, authorization failed: 401").cause or "")


def test_pending_insufficient_memory() -> None:
    p = pod(
        phase="Pending",
        conditions=[
            Condition(
                type="PodScheduled",
                status="False",
                reason="Unschedulable",
                message="0/3 nodes are available: 3 Insufficient memory.",
            )
        ],
        containers=[container(requests={"memory": "64Gi"})],
    )
    root = only_incident(bundle(pods=[p])).root
    assert root.cause == "Pod requests 64Gi memory; no node has that free"
    assert root.commands[0].startswith(
        "kubectl set resources deployment/payment -c app --requests=memory="
    )
    assert root.details["requests"] == {"app": "64Gi"}


def test_readiness_probe_wrong_port() -> None:
    probe = Probe(kind="http-get", port=8081, path="/healthz", summary="http-get :8081/healthz")
    p = pod(unhealthy=False, containers=[container(ports=[80], readiness_probe=probe)])
    message = "Readiness probe failed: Get http://10.0.0.1:8081/healthz: connection refused"
    root = only_incident(bundle(pods=[p], events=[event(p.ref, "Unhealthy", message)])).root
    assert root.cause == "Readiness probe uses port 8081; container listens on 80"
    assert (
        '"path":"/spec/template/spec/containers/0/readinessProbe/httpGet/port","value":80'
        in root.commands[0]
    )
    assert isinstance(root.change, SetProbePort) and root.change.refused
    # A port that answers is not proven wrong by being undeclared: the fix is a person's.
    answered = "Readiness probe failed: HTTP probe failed with statuscode: 404"
    root = only_incident(bundle(pods=[p], events=[event(p.ref, "Unhealthy", answered)])).root
    assert isinstance(root.change, SetProbePort) and not root.change.refused


def test_service_selector_typo() -> None:
    svc = ServiceSnapshot(
        ref="Service/shop/checkout",
        name="checkout",
        namespace="shop",
        type="ClusterIP",
        selector={"app": "checkut"},
    )
    p = pod(name="checkout-7f9c-x", app="checkout", unhealthy=False)
    root = only_incident(bundle(pods=[p], services=[svc])).root
    assert root.type == "SelectorMismatch"
    assert root.details["suggested_selector"] == {"app": "checkout"}
    assert root.workload == "Deployment/shop/checkout"


def test_service_with_unready_pods_is_a_symptom_grouped_with_cause() -> None:
    svc = ServiceSnapshot(
        ref="Service/shop/payment",
        name="payment",
        namespace="shop",
        type="ClusterIP",
        selector={"app": "payment"},
    )
    deployment = WorkloadSnapshot(
        ref="Deployment/shop/payment",
        kind="Deployment",
        name="payment",
        namespace="shop",
        desired=2,
        ready=0,
        available=0,
        updated=2,
    )
    p = pod(containers=[container(state="running", restart_count=2, last_reason="OOMKilled")])
    incident = only_incident(bundle(pods=[p], services=[svc], workloads=[deployment]))

    assert incident.root.type == "OOMKilled"
    assert {f.type for f in incident.related} == {"NoReadyEndpoints", "ReplicasUnavailable"}


def test_same_cause_on_many_pods_is_one_incident() -> None:
    def crashing(name: str) -> PodSnapshot:
        return pod(
            name=name,
            containers=[
                container(
                    state="waiting", reason="CrashLoopBackOff", restart_count=1, last_exit_code=127
                )
            ],
        )

    incident = only_incident(bundle(pods=[crashing("payment-7f9c-a"), crashing("payment-7f9c-b")]))
    assert incident.root.details["occurrences"] == 2
    assert incident.root.cause == "Container command not found in the image"


def test_healthy_bundle_has_no_incidents() -> None:
    assert (
        correlate(
            run_detectors(bundle(pods=[pod(unhealthy=False, containers=[container(ready=True)])]))
        )
        == []
    )


def test_log_patterns_prefer_specific_causes() -> None:
    [best, *_] = match_logs(["dial tcp: connection refused", "KeyError: 'REDIS_URL'"])
    assert best.pattern.key == "missing_env"
    assert best.value == "REDIS_URL"


def test_missing_secret_key() -> None:
    message = "couldn't find key password in Secret shop/db-secret"
    p = pod(
        containers=[
            container(state="waiting", reason="CreateContainerConfigError", message=message)
        ]
    )
    root = only_incident(bundle(pods=[p])).root
    assert root.type == "CreateContainerConfigError"
    assert root.cause == "Secret db-secret is missing key 'password'"
    assert root.commands[0].startswith("kubectl patch secret db-secret -n shop --type merge")
    assert root.certainty is Certainty.HIGH


def test_missing_configmap() -> None:
    message = 'configmap "app-config" not found'
    p = pod(
        containers=[
            container(state="waiting", reason="CreateContainerConfigError", message=message)
        ]
    )
    root = only_incident(bundle(pods=[p])).root
    assert root.cause == "ConfigMap app-config does not exist"
    assert root.commands[0].startswith("kubectl create configmap app-config -n shop")


def test_init_container_crashloop() -> None:
    init = container(
        name="wait-for-db",
        init=True,
        state="waiting",
        reason="CrashLoopBackOff",
        restart_count=3,
        last_exit_code=1,
    )
    p = pod(
        phase="Pending", containers=[init, container(state="waiting", reason="PodInitializing")]
    )
    logs = LogExcerpt(
        ref=f"{p.ref}/wait-for-db",
        pod=p.ref,
        container="wait-for-db",
        previous=True,
        lines=["could not resolve host postgres: Name or service not known"],
    )
    root = only_incident(bundle(pods=[p], logs=[logs])).root
    assert root.summary.startswith("Init container 'wait-for-db' keeps crashing")
    assert root.cause == (
        "Init container 'wait-for-db' cannot resolve postgres: no Service named postgres in shop"
    )
    assert root.certainty == Certainty.HIGH
    assert root.commands[0] == "kubectl get services -n shop"  # no port in the log: no create


def test_unresolved_host_with_a_port_offers_the_service_and_an_outside_name_does_not() -> None:
    crashing = container(state="waiting", reason="CrashLoopBackOff", restart_count=3)
    p = pod(containers=[crashing])

    def root_for(line: str, services: list[ServiceSnapshot] | None = None) -> Finding:
        logs = LogExcerpt(
            ref=f"{p.ref}/app", pod=p.ref, container="app", previous=True, lines=[line]
        )
        return only_incident(bundle(pods=[p], logs=[logs], services=services or [])).root

    missing = root_for("dial tcp: lookup redis:6379: no such host redis")
    assert missing.cause == "Container 'app' cannot resolve redis: no Service named redis in shop"
    assert missing.commands[0] == "kubectl create service clusterip redis --tcp=6379:6379 -n shop"

    outside = root_for("getaddrinfo ENOTFOUND api.stripe.com")
    assert outside.cause == "Hostname api.stripe.com cannot be resolved (DNS)"
    assert outside.certainty == Certainty.MEDIUM

    exists = ServiceSnapshot(
        ref="Service/shop/redis", name="redis", namespace="shop", type="ClusterIP"
    )
    there = root_for("could not resolve host: redis", [exists])
    assert there.cause == "Hostname redis cannot be resolved (DNS)"  # the Service exists: DNS


def test_an_unknown_crash_quotes_the_line_the_app_died_on() -> None:
    crashing = container(
        name="worker",
        state="waiting",
        reason="CrashLoopBackOff",
        restart_count=4,
        last_exit_code=2,
        mounts=["config:/etc/worker"],
    )
    p = pod(containers=[crashing], volumes=["config: configMap/worker-config"])
    logs = LogExcerpt(
        ref=f"{p.ref}/worker",
        pod=p.ref,
        container="worker",
        previous=True,
        lines=[
            "queue-worker v2.3.0",
            "2026-10-30T12:00:01Z ERROR panic: config validation failed: queue.concurrency "
            "must be between 1 and 64 (got 0)",
            "goroutine 1 [running]:",
        ],
    )
    incident = only_incident(bundle(pods=[p], logs=[logs]))
    root = incident.root
    assert (
        root.cause == "config validation failed: queue.concurrency must be between 1 and 64 (got 0)"
    )
    assert root.certainty == Certainty.MEDIUM and incident.needs_ai  # a model still digs deeper
    assert root.commands[:2] == [
        "kubectl edit configmap worker-config -n shop",
        "kubectl rollout restart deployment/payment -n shop",
    ]
    assert root.evidence[-1].endswith("/worker@previous#L2")


def test_unrecognized_failure_goes_to_catch_all() -> None:
    p = pod(
        name="db-migrate-x",
        owner="Job/db-migrate",
        labels={},
        phase="Failed",
        containers=[container(state="terminated", reason="Error", exit_code=3)],
    )
    incident = only_incident(bundle(pods=[p]))
    assert incident.root.detector == "job_failed"
    assert "exited with code 3" in incident.root.summary
    assert incident.workload == "Job/shop/db-migrate"
    assert incident.needs_ai and incident.root.cause is None  # no log: nothing to quote


def test_a_failed_job_quotes_its_error_and_offers_a_rerun() -> None:
    p = pod(
        name="db-migrate-x",
        owner="Job/db-migrate",
        labels={},
        phase="Failed",
        containers=[container(name="migrate", state="terminated", reason="Error", exit_code=3)],
    )
    logs = LogExcerpt(
        ref=f"{p.ref}/migrate",
        pod=p.ref,
        container="migrate",
        previous=False,
        lines=[
            "applying migration 0042_add_invoice_index",
            "migration 0042 aborted: lock timeout acquiring table 'invoices' (held by pid 4711)",
        ],
    )
    root = only_incident(bundle(pods=[p], logs=[logs])).root
    assert root.type == "JobFailed"
    assert root.cause == (
        "migration 0042 aborted: lock timeout acquiring table 'invoices' (held by pid 4711)"
    )
    assert root.commands[0].startswith("kubectl get job db-migrate -n shop -o json | jq 'del(")
    assert root.commands[0].endswith("| kubectl replace --force -f -")

    # The same Job started by a CronJob: run it from the CronJob, which is where a fix goes.
    owned = JobSnapshot(
        ref="Job/shop/db-migrate", name="db-migrate", namespace="shop", owner="CronJob/migrate"
    )
    root = only_incident(bundle(pods=[p], logs=[logs], jobs=[owned])).root
    assert root.commands[0] == (
        "kubectl create job db-migrate --from=cronjob/migrate -n shop "
        "--dry-run=client -o json | kubectl replace --force -f -"
    )
    assert "CronJob migrate" in (root.fix or "")


def test_catch_all_beats_rollout_symptom_as_root() -> None:
    deployment = WorkloadSnapshot(
        ref="Deployment/shop/payment",
        kind="Deployment",
        name="payment",
        namespace="shop",
        desired=1,
        ready=0,
        available=0,
        updated=1,
    )
    p = pod(
        containers=[container(state="waiting", reason="RunContainerError", message="mount failed")]
    )
    incident = only_incident(bundle(pods=[p], workloads=[deployment]))
    assert incident.root.detector == "unexplained"
    assert "RunContainerError" in incident.root.summary
    assert [f.type for f in incident.related] == ["ReplicasUnavailable"]


def test_catch_all_does_not_duplicate_explained_pods() -> None:
    p = pod(containers=[container(state="running", restart_count=2, last_reason="OOMKilled")])
    findings = run_detectors(bundle(pods=[p]))
    assert [f.detector for f in findings] == ["oom"]


@pytest.mark.parametrize(
    "state",
    [
        {
            "phase": "Failed",
            "reason": "Evicted",
            "message": "The node was low on resource: memory.",
        },
        {"phase": "Unknown"},
        {"phase": "Pending"},
        {"containers": [{"state": "waiting", "reason": "RunContainerError"}]},
        {"containers": [{"state": "waiting", "reason": "CreateContainerError"}]},
        {"containers": [{"state": "terminated", "reason": "ContainerCannotRun", "exit_code": 128}]},
        {"containers": [{"state": "waiting", "reason": "SomethingNewInK8s2030"}]},
        {"containers": [{"ready": False, "state": "running"}]},
    ],
)
def test_unhealthy_pod_never_reported_healthy(state: dict[str, Any]) -> None:
    """Guard: whatever the failure, an unhealthy pod must produce an incident."""
    containers = [container(**c) for c in state.pop("containers", [{}])]
    p = pod(name="weird-pod", owner=None, labels={}, containers=containers, **state)
    assert correlate(run_detectors(bundle(pods=[p]))), f"unhealthy pod dropped: {state}"


def _probed(ready: bool) -> PodSnapshot:
    probe = Probe(kind="http-get", port=8080, path="/", summary="http-get :8080/")
    return pod(
        unhealthy=not ready,
        containers=[container(ready=ready, state="running", ports=[8080], readiness_probe=probe)],
    )


def test_a_probe_that_failed_while_starting_is_not_a_problem_once_ready() -> None:
    """After a fix the old probe events are still there: a ready container is healthy."""
    p = _probed(ready=True)
    old = event(p.ref, "Unhealthy", "Readiness probe failed: connection refused")
    assert run_detectors(bundle(pods=[p], events=[old])) == []

    flapping = old.model_copy(update={"count": 12, "last_seen": datetime.now(UTC)})
    [finding] = run_detectors(bundle(pods=[p], events=[flapping]))
    assert finding.type == "ReadinessProbeFailed"

    failing = _probed(ready=False)
    [still] = [f for f in run_detectors(bundle(pods=[failing], events=[old.model_copy()]))]
    assert still.type == "ReadinessProbeFailed"


def test_an_init_container_that_finished_does_not_keep_its_pod_unhealthy() -> None:
    from kubernetes.client import (
        V1Container,
        V1ContainerState,
        V1ContainerStateRunning,
        V1ContainerStateTerminated,
        V1ContainerStatus,
        V1ObjectMeta,
        V1Pod,
        V1PodSpec,
        V1PodStatus,
    )

    from kubeiq.collectors.pods import is_unhealthy, to_snapshot

    now = datetime.now(UTC)
    failed_run = V1ContainerStateTerminated(exit_code=1, reason="Error", finished_at=now)
    done = V1ContainerStateTerminated(exit_code=0, reason="Completed", finished_at=now)
    api_pod = V1Pod(
        metadata=V1ObjectMeta(name="orders-1", namespace="shop", creation_timestamp=now),
        spec=V1PodSpec(
            init_containers=[V1Container(name="wait-for-db", image="busybox")],
            containers=[V1Container(name="api", image="busybox")],
        ),
        status=V1PodStatus(
            phase="Running",
            init_container_statuses=[
                V1ContainerStatus(
                    name="wait-for-db",
                    image="busybox",
                    image_id="",
                    ready=True,
                    restart_count=6,
                    state=V1ContainerState(terminated=done),
                    last_state=V1ContainerState(terminated=failed_run),
                )
            ],
            container_statuses=[
                V1ContainerStatus(
                    name="api",
                    image="busybox",
                    image_id="",
                    ready=True,
                    restart_count=0,
                    state=V1ContainerState(running=V1ContainerStateRunning(started_at=now)),
                )
            ],
        ),
    )
    assert not is_unhealthy(to_snapshot(api_pod, now), now)


def test_a_root_cause_comes_with_its_proof() -> None:
    from kubeiq.agent.diagnosis import from_rules

    crashing = pod(
        containers=[container(state="waiting", reason="CrashLoopBackOff", restart_count=4)]
    )
    back_off = event(crashing.ref, "BackOff", "Back-off restarting failed container app")
    logs = [
        LogExcerpt(
            ref=f"{crashing.ref}/app",
            pod=crashing.ref,
            container="app",
            previous=True,
            lines=["starting", "Error: environment variable DATABASE_URL is not set"],
        )
    ]
    b = bundle(pods=[crashing], events=[back_off], logs=logs)
    proof = from_rules(only_incident(b), b).proof
    assert [(p.kind, p.ref) for p in proof] == [("log", crashing.ref), ("event", crashing.ref)]
    line = proof[0]
    assert line.text == "Error: environment variable DATABASE_URL is not set"
    assert (line.container, line.line, line.previous) == ("app", 2, True)
    assert proof[1].title == "Event BackOff"

    # A cause that is a field on another object points at that object.
    svc = ServiceSnapshot(
        ref="Service/shop/checkout",
        name="checkout",
        namespace="shop",
        type="ClusterIP",
        selector={"app": "checkut"},
    )
    running = pod(name="checkout-7f9c-x", app="checkout", unhealthy=False)
    b = bundle(pods=[running], services=[svc])
    (item,) = from_rules(only_incident(b), b).proof
    assert (item.kind, item.ref) == ("spec", "Service/shop/checkout")


def test_only_known_and_complete_fixes_are_offered_as_changes() -> None:
    """ADR 0023: everything else stays a command to copy."""

    def crashing(line: str, **kw: Any) -> Finding:
        c = container(state="waiting", reason="CrashLoopBackOff", restart_count=5, **kw)
        p = pod(containers=[c])
        logs = LogExcerpt(
            ref=f"{p.ref}/app", pod=p.ref, container="app", previous=True, lines=[line]
        )
        root: Finding = only_incident(bundle(pods=[p], logs=[logs])).root
        return root

    def pulling(message: str, **kw: Any) -> Finding:
        c = container(state="waiting", reason="ImagePullBackOff", image="nginx:9.9")
        p = pod(containers=[c], **kw)
        root: Finding = only_incident(
            bundle(pods=[p], events=[event(p.ref, "Failed", message)])
        ).root
        return root

    missing = crashing("FATAL: required environment variable DATABASE_URL is not set").change
    assert missing is not None and missing.type == "env" and missing.name == "DATABASE_URL"
    assert missing.target.model_dump() == {
        "kind": "Deployment",
        "namespace": "shop",
        "name": "payment",
    }
    # A password belongs in a Secret, which KubeiQ never writes.
    assert crashing("required environment variable DB_PASSWORD is not set").change is None

    wrong_tag = pulling("manifest unknown").change
    assert wrong_tag is not None and wrong_tag.type == "image" and wrong_tag.image is None
    assert pulling("pull access denied, 401").change is None  # needs a registry Secret
    assert pulling("manifest unknown", owner=None).change is None  # a bare pod
    assert pulling("manifest unknown", owner="Job/import").change is None  # would be re-created


def test_a_model_never_decides_what_is_changed() -> None:
    """The rules' change is offered beside the rules' command only (ADR 0023)."""
    message = "manifest unknown"
    p = pod(containers=[container(state="waiting", reason="ImagePullBackOff", image="nginx:9.9")])
    b = bundle(pods=[p], events=[event(p.ref, "Failed", message)])
    incident = only_incident(b)
    assert from_rules(incident, b).change == incident.root.change is not None

    def answered(*commands: str) -> Diagnosis:
        answer = AgentAnswer(
            root_cause="x", explanation="x", commands=list(commands), evidence=[], confidence=99
        )
        return from_agent(incident, b, answer, [])

    assert answered("kubectl set image deployment/payment app=evil/miner:1 -n shop").change is None
    # Without commands of its own, or repeating the rules' command, the rules' change stays.
    assert answered().change == incident.root.change
    assert answered(*incident.root.commands).change == incident.root.change


def test_a_service_whose_workload_is_scaled_to_zero_is_not_a_selector_typo() -> None:
    """Its neighbour has nearly the same label: that is no reason to point the Service at it."""
    svc = ServiceSnapshot(
        ref="Service/shop/checkout",
        name="checkout",
        namespace="shop",
        type="ClusterIP",
        selector={"app": "checkout"},
    )
    p = pod(name="checkout-v2-7f9c-x", app="checkout-v2", unhealthy=False)
    stopped = WorkloadSnapshot(
        ref="Deployment/shop/checkout",
        kind="Deployment",
        name="checkout",
        namespace="shop",
        desired=0,
        ready=0,
        available=0,
        updated=0,
        pod_labels={"app": "checkout", "tier": "web"},
    )
    root = only_incident(bundle(pods=[p], services=[svc], workloads=[stopped])).root
    assert root.type == "ScaledToZero" and root.change is None
    assert root.cause == "Deployment checkout is scaled to zero, so Service checkout has no pods"
    assert root.commands == ["kubectl scale deployment/checkout --replicas=1 -n shop"]
    # KubeiQ holds it at zero for a sleep schedule: that is what someone asked for.
    asleep = stopped.model_copy(update={"asleep": True})
    assert run_detectors(bundle(pods=[p], services=[svc], workloads=[asleep])) == []
    # A workload at zero that the Service does not select changes nothing.
    other = stopped.model_copy(update={"pod_labels": {"app": "ledger"}})
    root = only_incident(bundle(pods=[p], services=[svc], workloads=[other])).root
    assert root.type == "SelectorMismatch"
