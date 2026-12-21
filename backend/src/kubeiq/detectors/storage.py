"""Storage: claims that never bind and volumes that cannot be mounted."""

import re

from kubeiq.collectors.models import ClaimSnapshot, EvidenceBundle, PodSnapshot
from kubeiq.detectors.helpers import events_for, workload_of
from kubeiq.detectors.models import Certainty, Finding, Severity
from kubeiq.detectors.registry import detector

# Re-create a claim with another class: storageClassName cannot be changed in place. The
# fields removed are the ones the API server filled in.
_RECREATE = (
    "kubectl get pvc {name} -n {namespace} -o json | jq 'del(.status, .metadata.uid, "
    ".metadata.resourceVersion, .metadata.creationTimestamp, .metadata.managedFields, "
    '.metadata.annotations, .metadata.finalizers) | .spec.storageClassName = "{cls}"\' '
    "| kubectl replace --force -f -"
)
_NO_CLASS = re.compile(r'storageclass\.storage\.k8s\.io "([^"]+)" not found')


def pods_using(bundle: EvidenceBundle, claim: ClaimSnapshot) -> list[PodSnapshot]:
    suffix = f": pvc/{claim.name}"
    return [
        p
        for p in bundle.pods
        if p.namespace == claim.namespace and any(v.endswith(suffix) for v in p.volumes)
    ]


@detector("pvc_pending")
def detect_pending_claims(bundle: EvidenceBundle) -> list[Finding]:
    findings = []
    for claim in bundle.claims:
        if claim.phase not in {"Pending", "Lost"}:
            continue
        events = events_for(bundle, claim.ref)
        users = pods_using(bundle, claim)
        text = " ".join(e.message for e in events)
        ns = f"-n {claim.namespace}"
        finding = Finding(
            detector="pvc_pending",
            type="VolumeClaimPending",
            severity=Severity.CRITICAL if users else Severity.WARNING,
            resource=claim.ref,
            workload=workload_of(users[0]) if users else claim.ref,
            summary=f"PersistentVolumeClaim {claim.name} is not bound to a volume"
            + (f", so {len(users)} pod(s) cannot start" if users else ""),
            evidence=[e.ref for e in events],
            commands=[f"kubectl describe pvc {claim.name} {ns}", "kubectl get storageclass"],
            verify=[f"kubectl get pvc {claim.name} {ns}"],
            details={"storage_class": claim.storage_class, "size": claim.size},
        )
        named = _NO_CLASS.search(text)
        wanted = (named.group(1) if named else None) or claim.storage_class
        known = bundle.storage_classes
        replacement = bundle.default_storage_class or (
            known[0] if known and len(known) == 1 else None
        )
        if claim.phase == "Lost":
            finding.type = "VolumeLost"
            finding.cause = f"The volume behind PersistentVolumeClaim {claim.name} no longer exists"
            finding.certainty = Certainty.HIGH
            finding.fix = "Restore the volume from a backup or snapshot, then re-create the claim"
        elif wanted and (named or (known is not None and wanted not in known)):
            finding.cause = (
                f"PersistentVolumeClaim {claim.name} asks for StorageClass {wanted}, "
                "which does not exist"
            )
            finding.certainty = Certainty.HIGH
            if replacement:
                finding.fix = (
                    f"Re-create the claim with a class the cluster has ({replacement}), "
                    f"or create StorageClass {wanted}"
                )
                finding.commands.insert(
                    0,
                    _RECREATE.format(name=claim.name, namespace=claim.namespace, cls=replacement),
                )
            else:
                finding.fix = f"Create StorageClass {wanted}, or re-create the claim with another"
        elif not wanted and known is not None and not bundle.default_storage_class:
            finding.cause = (
                f"PersistentVolumeClaim {claim.name} names no StorageClass and the cluster "
                "has no default one"
            )
            finding.certainty = Certainty.HIGH
            finding.fix = "Mark a StorageClass as the default, or name one in the claim"
            if known and len(known) == 1:
                finding.commands.insert(
                    0,
                    f"kubectl annotate storageclass {known[0]} "
                    "storageclass.kubernetes.io/is-default-class=true --overwrite",
                )
        elif any(e.reason == "ProvisioningFailed" for e in events):
            failed = next(e for e in events if e.reason == "ProvisioningFailed")
            finding.cause = (
                f"The storage provisioner cannot create the volume: {failed.message[:200]}"
            )
            finding.certainty = Certainty.MEDIUM
            finding.fix = "Fix what the provisioner reports (quota, zone, parameters of the class)"
        elif not users:
            continue  # waiting for its first pod is normal for many storage classes
        elif all(p.phase == "Pending" and not p.unhealthy for p in users):
            continue  # just created; give the provisioner a moment
        else:
            finding.cause = f"PersistentVolumeClaim {claim.name} has waited for a volume too long"
            finding.certainty = Certainty.LOW
        findings.append(finding)
    return findings


_MOUNT: list[tuple[str, str, str, str | None]] = [
    (
        r'configmap "([^"]+)" not found',
        "ConfigMap {0} does not exist; the pod mounts it as a volume",
        "Create ConfigMap {0}, or correct the name in the pod template",
        "kubectl create configmap {0} --from-file=<path-to-config-file> {ns}",
    ),
    (
        r'secret "([^"]+)" not found',
        "Secret {0} does not exist; the pod mounts it as a volume",
        "Create Secret {0}, or correct the name in the pod template",
        "kubectl create secret generic {0} --from-file=<path-to-secret-file> {ns}",
    ),
    (
        r'persistentvolumeclaim "([^"]+)" not found',
        "PersistentVolumeClaim {0} does not exist; the pod mounts it",
        "Create PersistentVolumeClaim {0}, or correct the claim name in the pod template",
        None,
    ),
    (
        r"references non-existent (?:config|secret) key: (\S+)",
        "The volume asks for key {0}, which the ConfigMap or Secret does not have",
        "Add the key, or remove it from the volume's items",
        None,
    ),
    (
        r"Multi-Attach error",
        "The volume is still attached to another node; it allows one node at a time",
        "Wait for the old pod to stop, or delete it if its node is gone",
        None,
    ),
]


@detector("failed_mount")
def detect_failed_mounts(bundle: EvidenceBundle) -> list[Finding]:
    findings = []
    for pod in bundle.pods:
        if pod.phase != "Pending":
            continue
        events = [
            e
            for e in events_for(bundle, pod.ref)
            if e.reason in {"FailedMount", "FailedAttachVolume"}
        ]
        if not events:
            continue
        text = " ".join(e.message for e in events)
        ns = f"-n {pod.namespace}"
        finding = Finding(
            detector="failed_mount",
            type="VolumeMountFailed",
            severity=Severity.CRITICAL,
            resource=pod.ref,
            workload=workload_of(pod),
            summary=f"Pod {pod.name} cannot start: a volume cannot be mounted",
            evidence=[e.ref for e in events],
            commands=[f"kubectl describe pod {pod.name} {ns}"],
            details={"message": events[0].message[:500]},
        )
        for pattern, cause, fix, command in _MOUNT:
            if found := re.search(pattern, text):
                value = found.group(1) if found.groups() else ""
                finding.cause, finding.fix = cause.format(value), fix.format(value)
                finding.certainty = Certainty.HIGH
                if command:
                    finding.commands.insert(0, command.format(value, ns=ns))
                break
        else:
            finding.cause = events[0].message[:200]
            finding.certainty = Certainty.MEDIUM
        findings.append(finding)
    return findings
