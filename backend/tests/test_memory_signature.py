"""The signature of a problem: the same for the same problem, whatever Kubernetes generated this
time, and different for a different problem. Built from what the detectors really find."""

from typing import Any

import pytest

from kubeiq.collectors.models import Condition, EvidenceBundle, LogExcerpt, Probe, WorkloadSnapshot
from kubeiq.detectors.correlate import correlate
from kubeiq.detectors.models import Incident
from kubeiq.detectors.registry import run_detectors
from kubeiq.memory.signature import Signature, normalise, signature_of, stable_workload
from tests.test_detectors import bundle, container, event, pod
from tests.test_detectors_pack2 import refused


def signed(found: EvidenceBundle | Incident) -> Signature:
    if isinstance(found, EvidenceBundle):
        found = correlate(run_detectors(found))[0]
    return signature_of(found)


def crash(
    *lines: str,
    name: str = "payment-7f9c8d6b5-x2k4q",
    app: str = "payment",
    container_name: str = "app",
    **kw: Any,
) -> Any:
    state: dict[str, Any] = {
        "state": "waiting",
        "reason": "CrashLoopBackOff",
        "restart_count": 5,
        "last_exit_code": 1,
    }
    c = container(name=container_name, **(state | kw))
    revision = name.removeprefix(f"{app}-").rsplit("-", 1)[0]
    p = pod(
        name,
        app,
        owner=f"ReplicaSet/{app}-{revision}",
        labels={"app": app, "pod-template-hash": revision},
        containers=[c],
    )
    log = LogExcerpt(ref=f"{p.ref}/{c.name}", pod=p.ref, container=c.name, previous=True)
    log.lines = list(lines)
    return bundle(pods=[p], logs=[log] if lines else [])


def pull(image: str, message: str, name: str = "payment-7f9c8d6b5-x2k4q") -> Any:
    c = container(state="waiting", reason="ImagePullBackOff", image=image, message=message)
    revision = name.removeprefix("payment-").rsplit("-", 1)[0]
    labels = {"app": "payment", "pod-template-hash": revision}
    p = pod(name, owner=f"ReplicaSet/payment-{revision}", labels=labels, containers=[c])
    return bundle(pods=[p])


def oom(limit: str, restarts: int = 3, name: str = "app") -> Any:
    c = container(
        name=name,
        state="waiting",
        reason="CrashLoopBackOff",
        last_reason="OOMKilled",
        restart_count=restarts,
        limits={"memory": limit},
    )
    return bundle(pods=[pod(containers=[c])])


def pending(message: str, cpu: str = "64", name: str = "payment-7f9c-abcde") -> Any:
    p = pod(
        name,
        phase="Pending",
        containers=[container(requests={"cpu": cpu})],
        conditions=[Condition(type="PodScheduled", status="False", message=message)],
    )
    return bundle(pods=[p])


def probe(port: int, ip: str = "10.244.0.5", **kw: Any) -> Any:
    c = container(
        ports=[8080], readiness_probe=Probe(kind="http-get", port=port, path="/ready", summary="x")
    )
    p = pod(containers=[c], **kw)
    text = f'Readiness probe failed: Get "http://{ip}:{port}/ready": dial tcp {ip}:{port}: refused'
    return bundle(pods=[p], events=[event(p.ref, "Unhealthy", text)])


MISSING = "FATAL: required environment variable {} is not set"

# Two times of one problem.
SAME = {
    "missing variable, new pods, more restarts": (
        crash(MISSING.format("DATABASE_URL")),
        crash(
            "2026-12-21T10:00:01Z " + MISSING.format("DATABASE_URL"),
            name="payment-6858dfbd56-9zqwl",
            restart_count=41,
        ),
    ),
    "an unknown error with ids, times and addresses in it": (
        crash(
            "2026-12-21T10:00:01.120Z ERROR request_id=8f3a91c2 worker 7 gave up after 31.2s: "
            "invalid answer from 10.0.3.17:5432 (pod payment-7f9c8d6b5-x2k4q, v1.4.2)"
        ),
        crash(
            "2027-01-03T23:14:59.004Z ERROR request_id=01b7ffe0 worker 12 gave up after 4.7s: "
            "invalid answer from 10.244.13.170:5432 (pod payment-5d4c7b9f8-w8n2p, v1.5.0-rc.1)",
            name="payment-5d4c7b9f8-w8n2p",
        ),
    ),
    "a long line that the root cause cuts at another place": (
        crash("fatal: bad tenant 10.0.0.1 " + "abc " * 60),
        crash("fatal: bad tenant 10.244.133.217 " + "abc " * 60),
    ),
    "a crash that says nothing": (crash(restart_count=3), crash(restart_count=250)),
    "out of memory at another limit": (oom("256Mi"), oom("512Mi", restarts=90)),
    "another tag that does not exist": (
        pull("registry:5000/shop/pay:1.5.0", "manifest unknown"),
        pull("registry:5000/shop/pay:2.0.0-rc1", "not found", "payment-5d4c7b9f8-w8n2p"),
    ),
    "a tag without a registry": (pull("nginx:1.29-no", "not found"), pull("nginx:9", "not found")),
    "too little cpu, another request": (
        pending("0/3 nodes are available: 3 Insufficient cpu."),
        pending("0/7 nodes are available: 7 Insufficient cpu.", cpu="4500m"),
    ),
    "a failing probe on another pod address": (probe(8080), probe(8080, ip="10.244.9.81")),
    "a full quota, other numbers": (
        refused(
            'pods "payment-6858dfbd56-abcde" is forbidden: exceeded quota: team, '
            "requested: pods=1, used: pods=3, limited: pods=3"
        ),
        refused(
            'pods "payment-6858dfbd56-zzzzz" is forbidden: exceeded quota: team, '
            "requested: pods=1, used: pods=10, limited: pods=10"
        ),
    ),
}

BASE = crash(MISSING.format("DATABASE_URL"))
DIFFERENT = {
    "another variable": (BASE, crash(MISSING.format("REDIS_URL"))),
    "another workload": (
        BASE,
        crash(MISSING.format("DATABASE_URL"), name="web-7f9c-x2k4q", app="web"),
    ),
    "another container": (BASE, crash(MISSING.format("DATABASE_URL"), container_name="sidecar")),
    "another kind of problem": (crash(), oom("256Mi")),
    "another container out of memory": (oom("256Mi"), oom("256Mi", name="sidecar")),
    "another exit code": (crash(last_exit_code=1), crash(last_exit_code=3)),
    "another dependency by its port": (
        crash("error: invalid answer from 10.0.0.1:5432"),
        crash("error: invalid answer from 10.0.0.1:6379"),
    ),
    "another dependency by its name": (
        crash("error: invalid answer from orders-db-1"),
        crash("error: invalid answer from orders-db-2"),
    ),
    "not found and not allowed": (
        pull("shop/pay:1.5.0", "not found"),
        pull("shop/pay:1.5.0", "unauthorized"),
    ),
    "another image": (pull("shop/pay:1.5.0", "not found"), pull("shop/pai:1.5.0", "not found")),
    "no room and a taint": (
        pending("3 Insufficient cpu."),
        pending("3 node(s) had untolerated taint {gpu: true}"),
    ),
    "another probe port": (probe(8080), probe(9090)),
    "another HTTP status": (
        crash("error: the api failed with status 401"),
        crash("error: the api failed with status 503"),
    ),
}


@pytest.mark.parametrize("name", SAME)
def test_the_same_problem_has_one_signature(name: str) -> None:
    first, second = (signed(b) for b in SAME[name])
    assert (first.type, first.reason) == (second.type, second.reason)
    assert first.id == second.id and first.pattern == second.pattern


@pytest.mark.parametrize("name", DIFFERENT)
def test_a_different_problem_has_another(name: str) -> None:
    first, second = (signed(b) for b in DIFFERENT[name])
    assert first.id != second.id and first.pattern != second.pattern


def test_the_pattern_is_the_same_problem_in_another_namespace() -> None:
    here = correlate(run_detectors(BASE))[0]
    there = here.model_copy(update={"workload": "Deployment/shop-eu/payment"})
    assert signature_of(here).id != signature_of(there).id
    assert signature_of(here).pattern == signature_of(there).pattern


def test_generated_names_go_and_real_ones_stay() -> None:
    assert stable_workload("Job/shop/backup-29384710") == "Job/shop/backup"
    assert stable_workload("Job/shop/backup-manual-1221100001") == "Job/shop/backup"
    assert stable_workload("Pod/shop/web-7d9f8b6c5d-x2x4z") == "Pod/shop/web"
    assert stable_workload("Pod/shop/web-https") == "Pod/shop/web-https"
    assert stable_workload("Deployment/shop/web-2") == "Deployment/shop/web-2"


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("Secret db-creds is missing key 'password'", "secret db-creds is missing key 'password'"),
        ("dial tcp 10.0.0.9:6379: connection refused", "dial tcp <ip>:6379: connection refused"),
        ("read tcp 10.0.0.9:48712->10.1.2.3:5432: timeout", "read tcp <ip>:#-><ip>:5432: timeout"),
        (
            "Get http://api.shop:8080/v2/items returned 502",
            "get http://api.shop:8080/v2/items returned 502",
        ),
        ("volume pvc-0b9c2f4e-1111-2222-3333-444455556666 lost", "volume pvc-# lost"),
        ("panic at /src/main.go:42:17, goroutine 118", "panic at /src/main.go:#, goroutine #"),
        ("Dec 21 10:00:01 S3_BUCKET is empty in python3.12", "# s3_bucket is empty in python#"),
        ("used 1200Mi of 1Gi, 3 retries in 45s", "used # of #, # retries in #"),
        ("no Service orders (the namespace has Service order)", "no service orders"),
    ],
)
def test_what_is_taken_out_of_a_reason(text: str, reason: str) -> None:
    assert normalise(text) == reason


# Memories are found by these values. If this fails, a detector's wording or the signature changed
# and every memory people have would be lost: keep the value (map the new wording to the old in
# memory/signature.py), do not update it here.
PINNED: dict[str, tuple[Any, str, str]] = {
    "env": (
        BASE,
        "environment variable database_url is missing",
        "362bed5396afbc472e32cbfb20a624b2",
    ),
    "crash": (
        crash("error: invalid answer from 10.0.0.1:5432 after 3s"),
        "invalid answer from <ip>:5432 after #",
        "2817feeeef6174c94e1158948b0c5696",
    ),
    "silent crash": (
        crash(),
        "container 'app' keeps crashing (# restarts, last exit code 1)",
        "110d8501d82e49f52cfbc30fabc08c35",
    ),
    "oom": (oom("256Mi"), "", "82032b50b483871b026521a3de1ff093"),
    "pull": (
        pull("shop/pay:1.5.0", "not found"),
        "image shop/pay not found in the registry (wrong tag or name)",
        "73036522c371f2cdb5b34940e414ab91",
    ),
    "pending": (
        pending("3 Insufficient cpu."),
        "pod requests # cpu; no node has that free",
        "b56485937e43adfa25e55e778e79437a",
    ),
    "probe": (
        probe(9090),
        "readiness probe uses port 9090; container listens on #",
        "4501a998fbc071a8721429f380fb4953",
    ),
    "quota": (
        SAME["a full quota, other numbers"][0],
        "resourcequota team allows pods=# and # is in use; a new pod needs # more",
        "d33a86d6683e6d1a4a323b17b96619dc",
    ),
}


def test_signatures_do_not_change_between_versions() -> None:
    found = {name: signed(b).id for name, (b, _, _) in PINNED.items()}
    assert found == {name: value for name, (_, _, value) in PINNED.items()}
    reasons = {name: signed(b).reason for name, (b, _, _) in PINNED.items()}
    assert reasons == {name: reason for name, (_, reason, _) in PINNED.items()}


def test_a_workload_that_is_only_short_of_replicas() -> None:
    def short(ready: int) -> Any:
        w = WorkloadSnapshot(
            ref="Deployment/shop/payment",
            kind="Deployment",
            name="payment",
            namespace="shop",
            desired=3,
            ready=ready,
            available=ready,
            updated=3,
        )
        return bundle(workloads=[w])

    assert signed(short(0)).id == signed(short(2)).id
