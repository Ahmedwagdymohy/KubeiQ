"""Read KubeLinter's report (``kube-linter lint --format json``): one entry per check and object.

KubeLinter has no severities, so they come from the table here. A check KubeiQ does not know keeps
its own name and counts as low.
"""

from typing import Any

from kubeiq.products.security.models import Category, Check, Finding, ScanResult, Severity, Target

CHECKS: dict[str, tuple[Severity, str]] = {
    "privileged-container": ("high", "Container is privileged"),
    "docker-sock": ("high", "Mounts the container runtime's socket"),
    "host-ipc": ("high", "Shares the node's IPC"),
    "host-network": ("high", "Uses the node's network"),
    "host-pid": ("high", "Shares the node's processes"),
    "sensitive-host-mounts": ("high", "Mounts a sensitive folder of the node"),
    "access-to-secrets": ("medium", "Role can read Secrets"),
    "access-to-create-pods": ("medium", "Role can create pods"),
    "cluster-admin-role-binding": ("high", "Binds the cluster-admin role"),
    "env-var-secret": ("medium", "Puts a secret in an environment variable"),
    "read-secret-from-env-var": ("low", "Reads a Secret through an environment variable"),
    "privilege-escalation-container": ("medium", "Can elevate its own privileges"),
    "run-as-non-root": ("medium", "Runs as root user"),
    "drop-net-raw-capability": ("low", "Keeps the NET_RAW capability"),
    "no-read-only-root-fs": ("low", "Root file system is not read-only"),
    "writable-host-mount": ("medium", "Mounts a folder of the node with write access"),
    "ssh-port": ("low", "Exposes the SSH port"),
    "exposed-services": ("low", "Service is exposed outside the cluster"),
    "latest-tag": ("medium", "Image has no fixed version"),
    "unset-cpu-requirements": ("low", "CPU requests are not set"),
    "unset-memory-requirements": ("low", "Memory requests or limits are not set"),
    "dangling-service": ("low", "Service selects no pods"),
    "mismatching-selector": ("medium", "Selector does not match the pod labels"),
    "non-existent-service-account": ("medium", "Service account does not exist"),
    "default-service-account": ("low", "Uses the default service account"),
    "no-liveness-probe": ("low", "Has no liveness probe"),
    "no-readiness-probe": ("low", "Has no readiness probe"),
    "no-anti-affinity": ("low", "Replicas may all run on one node"),
}
_ACCESS = {"access-to-secrets", "access-to-create-pods", "cluster-admin-role-binding"}
_NETWORK = {"ssh-port", "exposed-services", "host-network", "dangling-service"}


def _category(check: str) -> Category:
    return "access" if check in _ACCESS else "network" if check in _NETWORK else "workload"


def parse(report: dict[str, Any]) -> tuple[ScanResult, str]:
    """The findings and KubeLinter's own version."""
    result = ScanResult()
    for entry in report.get("Reports") or []:
        check = str(entry.get("Check") or "")
        about = entry.get("Object") or {}
        obj = about.get("K8sObject") or {}
        kind = (obj.get("GroupVersionKind") or {}).get("Kind")
        if not check or not kind or not obj.get("Name"):
            continue
        severity, title = CHECKS.get(check, ("low", check.replace("-", " ").capitalize()))
        target = Target(kind=kind, name=obj["Name"], namespace=obj.get("Namespace") or None)
        result.findings.append(
            Finding(
                key=f"kubelinter:{check}:{target.ref}",
                title=title,
                severity=severity,
                category=_category(check),
                target=target,
                checks=[Check(tool="kubelinter", id=check, name=title)],
                description=str((entry.get("Diagnostic") or {}).get("Message") or ""),
                remediation=str(entry.get("Remediation") or ""),
                file=(about.get("Metadata") or {}).get("FilePath"),
            )
        )
    version = str((report.get("Summary") or {}).get("KubeLinterVersion") or "")
    return result, version
