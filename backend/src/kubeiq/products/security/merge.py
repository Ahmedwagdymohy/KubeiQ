"""Combine what the scanners found into one list: one finding per problem per object, ranked by
risk, plus a posture score.

Two reports are the same problem when they are on the same object and touch the same field
(``securityContext.runAsNonRoot``), whichever scanner or check made them. Kubescape names the
fields it wants changed; for Trivy's checks the field comes from the table below.
"""

import re
from collections import defaultdict
from collections.abc import Callable, Iterable

from kubeiq.products.security.models import (
    IN_CLUSTER,
    SEVERITIES,
    WEIGHT,
    Finding,
    FixPath,
    Scanner,
    ScanResult,
    Target,
    Vulnerability,
)

# Trivy check -> the fields it is about (same names as field_key gives Kubescape's fix paths).
TRIVY_FIELDS: dict[str, tuple[str, ...]] = {
    "KSV-0001": ("securityContext.allowPrivilegeEscalation",),
    "KSV-0003": ("securityContext.capabilities",),
    "KSV-0004": ("securityContext.capabilities",),
    "KSV-0106": ("securityContext.capabilities",),
    "KSV-0008": ("hostIPC",),
    "KSV-0009": ("hostNetwork",),
    "KSV-0010": ("hostPID",),
    "KSV-0011": ("resources.limits.cpu",),
    "KSV-0012": ("securityContext.runAsNonRoot",),
    "KSV-0020": ("securityContext.runAsUser", "securityContext.runAsNonRoot"),
    "KSV-0021": ("securityContext.runAsGroup", "securityContext.runAsNonRoot"),
    "KSV-0014": ("securityContext.readOnlyRootFilesystem",),
    "KSV-0015": ("resources.requests.cpu",),
    "KSV-0016": ("resources.requests.memory",),
    "KSV-0017": ("securityContext.privileged",),
    "KSV-0018": ("resources.limits.memory",),
    "KSV-0023": ("volumes.hostPath",),
    "KSV-0030": ("securityContext.seccompProfile",),
    "KSV-0104": ("securityContext.seccompProfile",),
    "KSV-0036": ("automountServiceAccountToken",),
    "KSV-0013": ("image.tag",),
}
# The same for KubeLinter's checks.
KUBELINTER_FIELDS: dict[str, tuple[str, ...]] = {
    "privilege-escalation-container": ("securityContext.allowPrivilegeEscalation",),
    "drop-net-raw-capability": ("securityContext.capabilities",),
    "host-ipc": ("hostIPC",),
    "host-network": ("hostNetwork",),
    "host-pid": ("hostPID",),
    "run-as-non-root": ("securityContext.runAsNonRoot",),
    "no-read-only-root-fs": ("securityContext.readOnlyRootFilesystem",),
    "privileged-container": ("securityContext.privileged",),
    "unset-cpu-requirements": ("resources.requests.cpu",),
    "unset-memory-requirements": ("resources.limits.memory",),
    "sensitive-host-mounts": ("volumes.hostPath",),
    "docker-sock": ("volumes.hostPath",),
    "latest-tag": ("image.tag",),
}
# Checks about network policies name no field: they are about an object that is not there.
NETWORK_CHECKS: dict[tuple[str, str], str] = {
    ("kubescape", "C-0030"): "networkPolicy",
    ("kubescape", "C-0260"): "networkPolicy",
    ("kubescape", "C-0054"): "networkPolicy",
    ("kubescape", "C-0206"): "networkPolicy",
    ("kubeiq", "NET-INGRESS"): "networkPolicy",
    ("kubeiq", "NET-EGRESS"): "networkPolicy",
    ("kubeiq", "NET-NAMESPACE"): "networkPolicy",
}
# KubeiQ read the policies themselves, so its words are the more exact ones.
_VOICE = {"kubeiq": 0, "trivy": 1}
# Checks that are the same rule in both scanners but name no single field.
SAME_CHECK = {("trivy", "KSV-0118"): ("kubescape", "C-0211")}
UMBRELLA = 3  # a finding about more fields than this never joins others
BUILT_IN_ROLES = {"admin", "edit", "view", "cluster-admin"}
SYSTEM_NAMESPACES = {"kube-system", "kube-public", "kube-node-lease", "local-path-storage"}
_PRIVILEGE_FIELDS = {
    "securityContext.privileged",
    "securityContext.runAsNonRoot",
    "securityContext.allowPrivilegeEscalation",
    "hostPID",
    "hostIPC",
    "hostNetwork",
    "volumes.hostPath",
}
_CIS_PREFIX = re.compile(r"^CIS-[\d.]+\s+")


def field_key(path: str) -> str:
    """spec.template.spec.containers[0].securityContext.seccompProfile.type
    -> securityContext.seccompProfile"""
    path = re.sub(r"\[\d*\]", "", path)
    path = path.rsplit("spec.", 1)[-1] if "spec." in path else path
    for anchor in ("securityContext.", "resources."):
        if anchor in path:
            rest = path.split(anchor, 1)[1].split(".")
            depth = 2 if anchor == "resources." else 1
            return anchor + ".".join(rest[:depth])
    parts = path.split(".")
    parts = [p for p in parts if p not in ("containers", "initContainers", "template")]
    return ".".join(parts[:2])


def _fields(finding: Finding) -> set[str]:
    keys = {field_key(f.path) for f in finding.fixes}
    for check in finding.checks:
        if check.tool in ("trivy", "trivy-operator"):
            keys.update(TRIVY_FIELDS.get(check.id, ()))
        if check.tool == "kubelinter":
            keys.update(KUBELINTER_FIELDS.get(check.id, ()))
        if network := NETWORK_CHECKS.get((check.tool, check.id)):
            keys.add(network)
    return keys


def clean_title(title: str) -> str:
    return _CIS_PREFIX.sub("", title).replace("\\_", "_").rstrip(".")


def _join(group: list[Finding]) -> Finding:
    group.sort(key=lambda f: (SEVERITIES.index(f.severity), _VOICE.get(f.checks[0].tool, 2)))
    severity = group[0].severity
    # The words are those of a scanner KubeiQ ran, when one reported it: a report that was read
    # from the cluster (reports.py) is written by whoever may create it there.
    group.sort(key=lambda f: (f.checks[0].tool in IN_CLUSTER, f.checks[0].tool != "kubeiq"))
    lead = group[0]
    own = [
        f for f in group if (f.checks[0].tool in IN_CLUSTER) == (lead.checks[0].tool in IN_CLUSTER)
    ]
    checks, seen = [], set()
    fixes: list[FixPath] = []
    for f in group:
        for c in f.checks:
            if (c.tool, c.id) not in seen:
                seen.add((c.tool, c.id))
                checks.append(c)
        for fix in f.fixes:
            if all(fix.path != x.path for x in fixes):
                fixes.append(fix)
    description = lead.description or next((f.description for f in own if f.description), "")
    remediation = lead.remediation or next((f.remediation for f in own if f.remediation), "")
    return lead.model_copy(
        update={
            "key": f"{lead.target.ref}:{'+'.join(sorted(f'{c.tool}:{c.id}' for c in checks))}",
            "title": clean_title(lead.title),
            "severity": severity,
            "checks": checks,
            "fixes": fixes,
            "description": description,
            "remediation": remediation,
        }
    )


def _root(parent: list[int], i: int) -> int:
    while parent[i] != i:
        parent[i] = parent[parent[i]]
        i = parent[i]
    return i


def merge_findings(findings: Iterable[Finding]) -> list[Finding]:
    by_target: dict[str, list[Finding]] = defaultdict(list)
    for f in findings:
        by_target[f.target.ref].append(f)
    merged: list[Finding] = []
    for group in by_target.values():
        # The same check on the same object (once per container) is one finding.
        same: dict[tuple[str, str], list[Finding]] = defaultdict(list)
        for f in group:
            check = (f.checks[0].tool, f.checks[0].id)
            same[SAME_CHECK.get(check, check)].append(f)
        singles = [_join(g) for g in same.values()]
        # Then join findings that touch a common field (union-find over shared fields).
        parent = list(range(len(singles)))

        owner: dict[str, int] = {}
        for i, f in enumerate(singles):
            keys = _fields(f)
            if len(keys) > UMBRELLA:
                continue  # a broad check ("apply a security context") stays on its own
            for key in keys:
                if key in owner:
                    parent[_root(parent, i)] = _root(parent, owner[key])
                else:
                    owner[key] = i
        clusters: dict[int, list[Finding]] = defaultdict(list)
        for i, f in enumerate(singles):
            clusters[_root(parent, i)].append(f)
        merged.extend(_join(c) if len(c) > 1 else c[0] for c in clusters.values())
    return merged


def rank(
    findings: list[Finding], vulnerabilities: list[Vulnerability], exposed: set[str]
) -> list[Finding]:
    """Order by risk: severity first, raised when the object is reachable from outside the
    cluster, runs with extra privilege or ships critical CVEs that have a fix; lowered for
    Kubernetes' own system namespaces."""
    privileged: set[str] = set()
    for f in findings:
        if _fields(f) & _PRIVILEGE_FIELDS:
            privileged.add(f.target.ref)
    fixable: dict[str, int] = defaultdict(int)
    for v in vulnerabilities:
        if v.severity == "critical" and v.fixed:
            for w in v.workloads:
                if w.loaded is not False:  # a package nothing loads does not raise the risk
                    fixable[w.ref] += 1
    for f in findings:
        ref = f.target.ref
        risk = WEIGHT[f.severity] * 10
        reasons: list[str] = []
        if ref in exposed:
            risk += 30
            reasons.append("Reachable from outside the cluster")
        if ref in privileged:
            risk += 15
            reasons.append("Runs as root or with extra privileges")
        if fixable.get(ref):
            risk += 15
            reasons.append(f"Its images have {fixable[ref]} critical CVEs with a fix")
        if system_owned(f.target):
            risk //= 2
            reasons.append("Part of Kubernetes or the cluster's own add-ons")
        f.risk, f.reasons = risk, reasons
    return sorted(findings, key=lambda f: (-f.risk, f.target.ref, f.title))


def system_owned(target: Target) -> bool:
    if target.namespace in SYSTEM_NAMESPACES:
        return True
    return target.kind in ("ClusterRole", "ClusterRoleBinding") and (
        target.name in BUILT_IN_ROLES or target.name.startswith(("system:", "kubeadm:"))
    )


def _in_its_namespace(finding: Finding) -> Finding:
    """A namespace belongs to itself: who may see it sees what is wrong with it, and every
    scanner's report about it lands on one object."""
    if finding.target.kind == "Namespace" and finding.target.namespace is None:
        finding.target = finding.target.model_copy(update={"namespace": finding.target.name})
    return finding


def combine(
    results: list[ScanResult],
    exposed: set[str],
    mark: Callable[[list[Vulnerability]], object] | None = None,
) -> ScanResult:
    """Without Kubescape, the first result with weights sets the fallback score. ``mark`` is
    given the vulnerabilities once each is one row, to say what is loaded at runtime."""
    weighted = next((r for r in results if r.passed_weight + r.failed_weight), ScanResult())
    findings = merge_findings(_in_its_namespace(f) for r in results for f in r.findings)
    vulnerabilities, extra_images = merge_vulnerabilities(
        v for r in results for v in r.vulnerabilities
    )
    if mark is not None:
        mark(vulnerabilities)  # after the scanners' rows are one, before anything is ranked
    # What no workload loads at runtime comes after everything else (inuse.py).
    vulnerabilities.sort(
        key=lambda v: (
            v.loaded is False,
            SEVERITIES.index(v.severity),
            v.loaded is not True,
            v.fixed is None,
            v.image,
            v.id,
        )
    )
    return ScanResult(
        findings=rank(findings, vulnerabilities, exposed),
        vulnerabilities=vulnerabilities,
        controls=[c for r in results for c in r.controls],
        frameworks=[f for r in results for f in r.frameworks],
        coverage=[w for r in results for w in r.coverage],
        rules=[rule for r in results for rule in r.rules],
        images=sum(r.images for r in results) + extra_images,
        images_failed=[i for r in results for i in r.images_failed],
        compliance=next((r.compliance for r in results if r.compliance is not None), None),
        checked=weighted.checked,
        passed_weight=weighted.passed_weight,
        failed_weight=weighted.failed_weight,
    )


def image_name(image: str) -> str:
    """One name for an image however it is written: nginx:1.27 is docker.io/library/nginx:1.27."""
    for prefix in ("index.docker.io/", "docker.io/", "registry-1.docker.io/"):
        image = image.removeprefix(prefix)
    return image.removeprefix("library/")


def image_repository(image: str) -> str:
    """The image without its tag and digest: what stays the same from one version to the next."""
    name = image_name(image).split("@", 1)[0]
    head, _, last = name.rpartition("/")
    last = last.split(":", 1)[0]
    return f"{head}/{last}" if head else last


def merge_vulnerabilities(found: Iterable[Vulnerability]) -> tuple[list[Vulnerability], int]:
    """The same CVE in the same package of the same image is one row that names every scanner
    which reported it. Also returns how many images only a report in the cluster knew."""
    merged: dict[tuple[str, str, str], Vulnerability] = {}
    ours: set[str] = set()
    theirs: set[str] = set()
    for v in found:
        if not v.scanners:
            v.scanners = [Scanner(tool="trivy")]  # the version is filled in by ``stamp``
        own = any(s.tool not in IN_CLUSTER for s in v.scanners)
        (ours if own else theirs).add(image_name(v.image))
        key = (image_name(v.image), v.id, v.package)
        known = merged.get(key)
        if known is None:
            merged[key] = v
            continue
        if own and all(s.tool in IN_CLUSTER for s in known.scanners):
            known, v = v, known  # the words of the scanner KubeiQ ran itself win
            merged[key] = known
        known.workloads += [w for w in v.workloads if w not in known.workloads]
        known.scanners += [s for s in v.scanners if s not in known.scanners]
        known.fixed = known.fixed or v.fixed
    return list(merged.values()), len(theirs - ours)


def stamp(result: ScanResult, versions: dict[str, str]) -> None:
    """Each result says which version of its scanner produced it."""
    for f in result.findings:
        for c in f.checks:
            c.version = c.version or versions.get(c.tool, "")
    for v in result.vulnerabilities:
        for s in v.scanners:
            s.version = s.version or versions.get(s.tool, "")


def score(result: ScanResult) -> int:
    """Kubescape's compliance score when it ran (the same number its frameworks are judged by);
    otherwise the severity-weighted share of Trivy's checks the cluster passes. 0-100."""
    if result.compliance is not None:
        return round(result.compliance)
    total = result.passed_weight + result.failed_weight
    return round(100 * result.passed_weight / total) if total else 100


def workload_ref(kind: str, name: str, namespace: str | None) -> str:
    return Target(kind=kind, name=name, namespace=namespace).ref
