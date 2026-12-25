"""Detector Pack 2: storage, quota, admission, autoscalers, Ingress, Jobs, evictions, DNS."""

import json
import re
import shutil
import subprocess
from datetime import timedelta
from typing import Any

import pytest

from kubeiq.collectors.models import (
    AutoscalerSnapshot,
    CertificateSnapshot,
    ClaimSnapshot,
    Condition,
    CronJobSnapshot,
    IngressBackend,
    IngressSnapshot,
    JobSnapshot,
    LogExcerpt,
    ServiceSnapshot,
    WebhookSnapshot,
    WorkloadSnapshot,
)
from kubeiq.detectors.commands import is_fix
from kubeiq.detectors.correlate import correlate
from kubeiq.detectors.jobs import rerun_command
from kubeiq.detectors.models import Certainty, Severity
from kubeiq.detectors.registry import run_detectors
from tests.test_detectors import NOW, bundle, container, event, only_incident, pod

RS = "ReplicaSet/shop/payment-7f9c"


def deployment(name: str = "payment", desired: int = 2, ready: int = 0) -> WorkloadSnapshot:
    return WorkloadSnapshot(
        ref=f"Deployment/shop/{name}",
        kind="Deployment",
        name=name,
        namespace="shop",
        desired=desired,
        ready=ready,
        available=ready,
        updated=ready,
        selector={"app": name},
    )


def quiet_bundle(b: Any) -> bool:
    return correlate(run_detectors(b)) == []


RETRY = (
    'kubectl annotate replicaset payment-7f9c kubeiq.io/retried-at="$(date +%s)" '
    "--overwrite -n shop"
)


def refused(message: str, **kw: Any) -> Any:
    return only_incident(
        bundle(
            workloads=[deployment()],
            events=[event(RS, "FailedCreate", f"Error creating: {message}")],
            **kw,
        )
    )


def test_quota_exceeded_names_the_quota_and_raises_it_for_the_missing_pods() -> None:
    incident = refused(
        'pods "payment-7f9c-x" is forbidden: exceeded quota: team-quota, '
        "requested: requests.cpu=500m, used: requests.cpu=1500m, limited: requests.cpu=2"
    )
    root = incident.root
    assert incident.workload == "Deployment/shop/payment"
    assert root.type == "QuotaExceeded" and root.certainty == Certainty.HIGH
    assert "team-quota allows requests.cpu=2 and 1500m is in use" in root.cause
    # Two replicas are missing: 1500m + 2 x 500m.
    assert root.commands[0] == (
        "kubectl patch resourcequota team-quota -n shop --type merge "
        '-p \'{"spec":{"hard":{"requests.cpu":"2500m"}}}\''
    )
    # After many refusals the controller waits minutes between tries: a note makes it try now.
    assert root.commands[1] == RETRY


def test_a_refusal_from_before_the_fix_is_not_reported() -> None:
    # Events stay for an hour; the Deployment has all its pods again.
    message = "Error creating: exceeded quota: q, requested: pods=1, used: pods=1, limited: pods=1"
    healed = bundle(
        workloads=[deployment(desired=2, ready=2)],
        events=[event(RS, "FailedCreate", message)],
    )
    assert quiet_bundle(healed)


def test_quota_that_requires_limits() -> None:
    root = refused(
        'pods "p" is forbidden: failed quota: team-quota: must specify limits.cpu,limits.memory'
    ).root
    assert root.type == "QuotaExceeded"
    assert "requires every container to set limits.cpu, limits.memory" in root.cause
    assert root.commands[0] == (
        "kubectl set resources deployment/payment "
        "--limits=cpu=<cpu-limit>,memory=<memory-limit> -n shop"
    )


def test_limit_range_maximum() -> None:
    root = refused(
        'pods "p" is forbidden: maximum cpu usage per Container is 500m, but limit is 2'
    ).root
    assert root.type == "LimitRangeRejected"
    assert root.cause == (
        "The namespace's LimitRange allows at most 500m cpu per container; "
        "this one has a limit of 2"
    )
    assert root.commands[0] == "kubectl set resources deployment/payment --limits=cpu=500m -n shop"


def test_missing_service_account() -> None:
    root = refused(
        'pods "payment-7f9c-" is forbidden: error looking up service account shop/payments: '
        'serviceaccount "payments" not found'
    ).root
    assert root.type == "ServiceAccountMissing"
    assert root.commands[:2] == [
        "kubectl create serviceaccount payments -n shop",
        RETRY,
    ]


def test_unreachable_webhook_names_its_configuration() -> None:
    message = (
        'Internal error occurred: failed calling webhook "policy.example.com": failed to call '
        'webhook: Post "https://policy.infra.svc:443/validate?timeout=5s": '
        'service "policy" not found'
    )
    hooks = [
        WebhookSnapshot(
            kind="validatingwebhookconfiguration",
            name="image-policy",
            webhooks=["other.example.com", "policy.example.com"],
        )
    ]
    root = refused(message, webhooks=hooks).root
    assert root.type == "WebhookUnreachable"
    assert "its Service policy does not exist" in root.cause
    assert root.commands[0] == (
        "kubectl patch validatingwebhookconfiguration image-policy --type json -p "
        '\'[{"op":"replace","path":"/webhooks/1/failurePolicy","value":"Ignore"}]\''
    )
    # Without access to the configurations there is no fix to offer, only where to look.
    assert not is_fix(refused(message).root.commands[0])


def test_denied_by_policy_and_pod_security() -> None:
    denied = refused(
        'admission webhook "validate.kyverno.svc" denied the request: images must come from '
        "registry.internal"
    ).root
    assert denied.type == "AdmissionDenied" and "registry.internal" in denied.cause
    security = refused(
        'pods "p" is forbidden: violates PodSecurity "restricted:latest": '
        'allowPrivilegeEscalation != false (container "app" must set it)'
    ).root
    assert security.type == "PodSecurityViolation" and "'restricted'" in security.cause
    assert security.commands[0] == "kubectl edit deployment/payment -n shop"


def test_unknown_create_error_is_quoted_for_the_model() -> None:
    root = refused("something new the API server said").root
    assert root.type == "PodCreateFailed" and root.certainty == Certainty.MEDIUM
    assert root.cause == "something new the API server said"


def claim(**kw: Any) -> ClaimSnapshot:
    defaults = {
        "ref": "PersistentVolumeClaim/shop/data",
        "name": "data",
        "namespace": "shop",
        "phase": "Pending",
        "storage_class": "fast-ssd",
    }
    return ClaimSnapshot(**(defaults | kw))


def test_claim_with_a_storage_class_that_does_not_exist() -> None:
    waiting = pod(phase="Pending", volumes=["data: pvc/data"])
    incident = only_incident(
        bundle(
            pods=[waiting],
            claims=[claim()],
            storage_classes=["standard"],
            default_storage_class="standard",
        )
    )
    root = incident.root
    assert incident.workload == "Deployment/shop/payment"
    assert root.type == "VolumeClaimPending" and root.severity == Severity.CRITICAL
    assert root.cause == (
        "PersistentVolumeClaim data asks for StorageClass fast-ssd, which does not exist"
    )
    assert root.commands[0].startswith("kubectl get pvc data -n shop -o json | jq ")
    assert '.spec.storageClassName = "standard"' in root.commands[0]
    assert root.commands[0].endswith("| kubectl replace --force -f -")


def test_claim_waiting_for_its_first_pod_is_not_a_problem() -> None:
    quiet = bundle(
        claims=[claim(storage_class="standard")],
        storage_classes=["standard"],
        default_storage_class="standard",
    )
    assert quiet_bundle(quiet)
    # Nothing is concluded when the classes could not be read.
    assert quiet_bundle(bundle(claims=[claim()], storage_classes=None))


def test_claim_without_a_class_and_no_default() -> None:
    root = only_incident(
        bundle(claims=[claim(storage_class=None)], storage_classes=["standard"])
    ).root
    assert "names no StorageClass and the cluster has no default" in root.cause
    assert root.commands[0].startswith("kubectl annotate storageclass standard ")


def test_volume_from_a_configmap_that_does_not_exist() -> None:
    waiting = pod(phase="Pending", unhealthy=False)
    root = only_incident(
        bundle(
            pods=[waiting],
            events=[
                event(
                    waiting.ref,
                    "FailedMount",
                    'MountVolume.SetUp failed for volume "config" : configmap "worker-config" '
                    "not found",
                )
            ],
        )
    ).root
    assert root.type == "VolumeMountFailed" and root.certainty == Certainty.HIGH
    assert root.cause == "ConfigMap worker-config does not exist; the pod mounts it as a volume"
    assert root.commands[0] == (
        "kubectl create configmap worker-config --from-file=<path-to-config-file> -n shop"
    )


def hpa(**kw: Any) -> AutoscalerSnapshot:
    defaults = {
        "ref": "HorizontalPodAutoscaler/shop/payment",
        "name": "payment",
        "namespace": "shop",
        "target": "Deployment/shop/payment",
        "max_replicas": 4,
    }
    return AutoscalerSnapshot(**(defaults | kw))


def test_autoscaler_with_a_target_that_does_not_exist() -> None:
    broken = hpa(
        target="Deployment/shop/paymnt",
        conditions=[Condition(type="AbleToScale", status="False", reason="FailedGetScale")],
    )
    root = only_incident(
        bundle(workloads=[deployment(desired=1, ready=1)], autoscalers=[broken])
    ).root
    assert root.type == "ScaleTargetMissing"
    assert "targets Deployment paymnt, which does not exist" in root.cause
    assert root.commands[0] == (
        "kubectl patch hpa payment -n shop --type merge "
        '-p \'{"spec":{"scaleTargetRef":{"name":"payment"}}}\''
    )


def test_autoscaler_without_metrics() -> None:
    def no_metrics(message: str) -> Any:
        condition = Condition(
            type="ScalingActive",
            status="False",
            reason="FailedGetResourceMetric",
            message=message,
        )
        b = bundle(workloads=[deployment(desired=1, ready=1)], autoscalers=[hpa()])
        b.autoscalers[0].conditions = [condition]
        return only_incident(b).root

    request = no_metrics("the HPA was unable to compute: missing request for cpu in container app")
    assert request.type == "AutoscalerNoMetrics" and request.severity == Severity.WARNING
    assert request.commands[0] == (
        "kubectl set resources deployment/payment --requests=cpu=100m -n shop"
    )
    server = no_metrics("unable to fetch metrics from resource metrics API: not found")
    assert "metrics-server is missing" in server.cause
    assert "metrics-server" in server.commands[0]


def test_autoscaler_at_its_maximum() -> None:
    limited = hpa(
        current=4,
        conditions=[Condition(type="ScalingLimited", status="True", reason="TooManyReplicas")],
    )
    root = only_incident(
        bundle(workloads=[deployment(desired=4, ready=4)], autoscalers=[limited])
    ).root
    assert root.type == "AutoscalerAtMax"
    assert root.commands[0].endswith('-p \'{"spec":{"maxReplicas":6}}\'')


def service(name: str) -> ServiceSnapshot:
    return ServiceSnapshot(
        ref=f"Service/shop/{name}",
        name=name,
        namespace="shop",
        type="ClusterIP",
        selector={},
        ready_endpoints=1,
    )


def test_ingress_to_a_service_that_does_not_exist() -> None:
    ing = IngressSnapshot(
        ref="Ingress/shop/web",
        name="web",
        namespace="shop",
        backends=[
            IngressBackend(
                service="storefront-web",
                pointer="/spec/rules/0/http/paths/0/backend/service/name",
                host="shop.example.com",
                path="/",
            )
        ],
    )
    root = only_incident(bundle(services=[service("storefront")], ingresses=[ing])).root
    assert root.type == "IngressBackendMissing"
    assert root.commands[0] == (
        "kubectl patch ingress web -n shop --type json -p "
        '\'[{"op":"replace","path":"/spec/rules/0/http/paths/0/backend/service/name",'
        '"value":"storefront"}]\''
    )
    ing.backends[0].service = "storefront"
    assert quiet_bundle(bundle(services=[service("storefront")], ingresses=[ing]))


def test_certificate_about_to_expire() -> None:
    def cert(days: int, ready: bool = True) -> CertificateSnapshot:
        return CertificateSnapshot(
            ref="Certificate/shop/web-tls",
            name="web-tls",
            namespace="shop",
            ready=ready,
            not_after=NOW + timedelta(days=days),
            dns_names=["shop.example.com"],
        )

    assert quiet_bundle(bundle(certificates=[cert(60)]))
    soon = only_incident(bundle(certificates=[cert(5)])).root
    assert soon.type == "CertificateExpiring" and "expires in 5 day(s)" in soon.cause
    gone = only_incident(bundle(certificates=[cert(-2, ready=False)])).root
    assert gone.type == "CertificateExpired" and gone.severity == Severity.CRITICAL


def test_job_stopped_at_its_deadline() -> None:
    job = JobSnapshot(
        ref="Job/shop/export",
        name="export",
        namespace="shop",
        failed_reason="DeadlineExceeded",
        failed_message="Job was active longer than specified deadline",
        deadline_seconds=20,
    )
    root = only_incident(bundle(jobs=[job])).root
    assert root.type == "JobDeadlineExceeded"
    assert (
        root.cause == "Job export ran longer than its activeDeadlineSeconds (20s) and was stopped"
    )
    assert ".spec.activeDeadlineSeconds = <deadline-seconds>' | kubectl replace" in root.commands[0]

    # From a CronJob: the deadline belongs to the CronJob, or the next run fails the same way.
    job.owner = "CronJob/exports"
    root = only_incident(bundle(jobs=[job])).root
    assert root.commands[:2] == [
        "kubectl patch cronjob exports -n shop --type merge -p "
        '\'{"spec":{"jobTemplate":{"spec":{"activeDeadlineSeconds":<deadline-seconds>}}}}\'',
        "kubectl create job export --from=cronjob/exports -n shop "
        "--dry-run=client -o json | kubectl replace --force -f -",
    ]


UID = "3b26bcb2-65c8-49a6-8681-4db81d4899db"
GENERATED = {
    "batch.kubernetes.io/controller-uid": UID,
    "batch.kubernetes.io/job-name": "export",
    "controller-uid": UID,
    "job-name": "export",
}


def _sent_again(job: dict[str, Any], change: str = "") -> dict[str, Any]:
    """What the re-run command hands to ``kubectl replace``, using the jq step it contains."""
    jq = shutil.which("jq")
    if jq is None:
        pytest.skip("jq is not installed")
    step = re.search(r"jq '([^']+)'", rerun_command("export", "shop", change))
    assert step
    done = subprocess.run(  # noqa: S603 - our own command on our own input
        [jq, step.group(1)], input=json.dumps(job), capture_output=True, text=True, check=True
    )
    return dict(json.loads(done.stdout))


def _job_object(labels: dict[str, str], spec: dict[str, Any]) -> dict[str, Any]:
    owner = {"kind": "Workflow", "name": "w", "uid": "1", "controller": True}
    template = {"metadata": {"labels": dict(labels)}, "spec": {"restartPolicy": "Never"}}
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": "export",
            "namespace": "shop",
            "uid": UID,
            "resourceVersion": "1",
            "creationTimestamp": "2026-12-25T05:43:36Z",
            "labels": dict(labels),
            "ownerReferences": [owner],
        },
        "spec": {"backoffLimit": 0, "template": template} | spec,
        "status": {"failed": 1},
    }


def test_rerun_drops_what_the_api_server_generated() -> None:
    selector = {"matchLabels": {"batch.kubernetes.io/controller-uid": UID}}
    job = _job_object(GENERATED | {"app": "export"}, {"selector": selector})
    sent = _sent_again(job, ".spec.activeDeadlineSeconds = 600")
    assert UID not in json.dumps(sent) and "status" not in sent
    assert "selector" not in sent["spec"] and sent["spec"]["activeDeadlineSeconds"] == 600
    assert sent["metadata"]["labels"]["app"] == "export"
    assert sent["spec"]["template"]["metadata"]["labels"]["app"] == "export"
    assert sent["metadata"]["ownerReferences"][0]["name"] == "w"  # still belongs to its owner


def test_rerun_keeps_a_selector_the_author_wrote() -> None:
    selector = {"matchLabels": {"app": "export"}}
    job = _job_object({"app": "export"}, {"manualSelector": True, "selector": selector})
    assert _sent_again(job)["spec"]["selector"] == selector


def test_cronjob_that_missed_too_many_runs() -> None:
    cron = CronJobSnapshot(
        ref="CronJob/shop/report", name="report", namespace="shop", schedule="*/5 * * * *"
    )
    missed = event(
        cron.ref,
        "FailedNeedsStart",
        "Cannot determine if job needs to be started: too many missed start time (> 100). "
        "Set or decrease .spec.startingDeadlineSeconds or check clock skew",
    )
    root = only_incident(bundle(cronjobs=[cron], events=[missed])).root
    assert root.type == "CronJobNotRunning" and root.certainty == Certainty.HIGH
    assert root.commands[0] == (
        "kubectl patch cronjob report -n shop --type merge "
        '-p \'{"spec":{"startingDeadlineSeconds":300}}\''
    )


def test_evicted_pod_gets_a_request_and_a_clean_up() -> None:
    evicted = pod(
        phase="Failed",
        reason="Evicted",
        node="node-2",
        message="The node was low on resource: memory. Threshold quantity: 100Mi, available: "
        "80Mi. Container app was using 900Mi, request is 0, has larger consumption of memory.",
    )
    root = only_incident(bundle(pods=[evicted], workloads=[deployment(desired=1, ready=1)])).root
    assert root.type == "Evicted" and root.severity == Severity.WARNING
    assert "container 'app' used 900Mi with a request of 0" in root.cause
    assert root.commands[0] == (
        "kubectl set resources deployment/payment -c app --requests=memory=960Mi -n shop"
    )
    assert root.commands[-1] == (
        "kubectl delete pods -n shop -l app=payment --field-selector=status.phase=Failed"
    )


def test_cluster_dns_scaled_to_zero() -> None:
    dns = WorkloadSnapshot(
        ref="Deployment/kube-system/coredns",
        kind="Deployment",
        name="coredns",
        namespace="kube-system",
        desired=0,
        ready=0,
        available=0,
        updated=0,
    )
    root = only_incident(bundle(workloads=[dns])).root
    assert root.type == "ClusterDNSDown" and root.severity == Severity.CRITICAL
    assert root.commands[0] == "kubectl scale deployment/coredns --replicas=2 -n kube-system"


def test_forbidden_api_call_becomes_a_role_and_binding() -> None:
    crashing = pod(
        containers=[container(state="waiting", reason="CrashLoopBackOff", restart_count=4)]
    )
    line = (
        'Error from server (Forbidden): configmaps is forbidden: User "system:serviceaccount:'
        'shop:watcher" cannot list resource "configmaps" in API group "" in the namespace "shop"'
    )
    logs = [
        LogExcerpt(
            ref=f"{crashing.ref}/app",
            pod=crashing.ref,
            container="app",
            previous=True,
            lines=[line],
        )
    ]
    root = only_incident(bundle(pods=[crashing], logs=logs)).root
    assert root.cause == "ServiceAccount watcher is not allowed to list configmaps in shop"
    assert root.certainty == Certainty.HIGH
    assert root.commands[0] == (
        "kubectl create role watcher-configmaps-reader --verb=get,list,watch "
        "--resource=configmaps -n shop && kubectl create rolebinding watcher-configmaps-reader "
        "--role=watcher-configmaps-reader --serviceaccount=shop:watcher -n shop"
    )
    assert root.commands[1] == "kubectl rollout restart deployment/payment -n shop"
