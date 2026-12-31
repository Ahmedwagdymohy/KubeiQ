"""Results other tools already left in the cluster (ADR 0057): Trivy Operator's reports, policy
reports (Kyverno and whatever else writes the wg-policy format) and the Kubescape operator's
configuration scans. KubeiQ installs none of them and starts nothing: it lists the objects with its
read-only role and turns them into the same findings and vulnerabilities as its own scanners.

Whoever may create these objects chooses what they say. So a report in a namespace can only be
about that namespace, names must look like Kubernetes names, texts are cleaned, cut and redacted,
and a report can add a finding but never remove one. Trivy Operator's ExposedSecretReports are not
read: they quote parts of what they found.
"""

import re
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from loguru import logger

from kubeiq.clusters.kube import InvalidPathError, resource_path
from kubeiq.core.k8s import METADATA_LIST, get_json
from kubeiq.products.security import kubescape as kubescape_report
from kubeiq.products.security import trivy as trivy_report
from kubeiq.products.security.models import (
    Check,
    Finding,
    FixPath,
    Scanner,
    ScanResult,
    Severity,
    Source,
    Target,
    ToolRun,
    Vulnerability,
    severity_of,
)
from kubeiq.security.redaction import redact

PAGE = 250
MAX_OBJECTS = 3000  # reports of one kind
MAX_FINDINGS = 5000  # from one source
MAX_VULNERABILITIES = 20000
MAX_GETS = 200  # objects whose list entry is empty and that are read one at a time
MAX_OWNERS = 5000

_NAME = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._:-]{0,251}[A-Za-z0-9])?$")
_KIND = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,62}$")
_VERSION = re.compile(r"^v?[0-9][A-Za-z0-9.+_-]{0,39}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$")
_PACKAGE = re.compile(r"^[A-Za-z0-9@][A-Za-z0-9@._:/+~-]{0,199}$")
_IMAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,499}$")
_FIELD = re.compile(r"^[A-Za-z0-9_.\[\]/-]{1,300}$")  # a path in an object
_VALUE = re.compile(r"^[A-Za-z0-9_.:/-]{0,100}$")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_FIX_POLICY = "Change the object so that it meets the policy, or change the policy."
_KINDS = {  # Kubescape's labels say the kind in lower case
    "deployment": "Deployment",
    "statefulset": "StatefulSet",
    "daemonset": "DaemonSet",
    "replicaset": "ReplicaSet",
    "cronjob": "CronJob",
    "job": "Job",
    "pod": "Pod",
}


def text(value: Any, most: int) -> str:
    """Words from a report: no control characters, nothing that looks like a secret, not long."""
    if not isinstance(value, str):
        return ""
    return redact(" ".join(_CONTROL.sub(" ", value).split()))[:most]


def _matching(pattern: re.Pattern[str], value: Any) -> str:
    return value if isinstance(value, str) and pattern.match(value) else ""


def _target(kind: Any, name: Any, namespace: str | None) -> Target | None:
    kind, name = _matching(_KIND, kind), _matching(_NAME, name)
    return Target(kind=kind, name=name, namespace=namespace) if kind and name else None


@dataclass
class Read:
    """What one source said, and what was left out on the way."""

    tool: Source
    result: ScanResult = field(default_factory=ScanResult)
    versions: Counter[str] = field(default_factory=Counter)
    notes: list[str] = field(default_factory=list)
    objects: int = 0
    skipped: int = 0  # entries that named no object, or one in another namespace
    seconds: float = 0

    def run(self) -> ToolRun:
        notes = list(self.notes)
        if self.skipped:
            what = "1 entry was" if self.skipped == 1 else f"{self.skipped} entries were"
            notes.append(
                f"{what} left out: they named no object, or one outside the namespace of their "
                "report"
            )
        return ToolRun(
            tool=self.tool,
            version=", ".join(sorted(self.versions))[:60],
            ok=True,
            seconds=round(self.seconds, 1),
            notes=notes,
        )


Owners = dict[tuple[str, str, str], Target]


def _owner(target: Target, owners: Owners) -> Target:
    """The workload a person edits: reports are about the ReplicaSet or the Job."""
    return owners.get((target.kind, target.namespace or "", target.name), target)


# --- Trivy Operator -------------------------------------------------------------------------------

TRIVY_GROUP = "aquasecurity.github.io"
_TRIVY_CHECKS = (
    "configauditreports",
    "rbacassessmentreports",
    "infraassessmentreports",
    "clusterconfigauditreports",
    "clusterrbacassessmentreports",
    "clusterinfraassessmentreports",
)


def _trivy_target(obj: dict[str, Any], owners: Owners) -> Target | None:
    meta = obj.get("metadata") or {}
    labels, notes = meta.get("labels") or {}, meta.get("annotations") or {}
    name = labels.get("trivy-operator.resource.name") or notes.get("trivy-operator.resource.name")
    # The namespace is where the report is: a report cannot speak about another one.
    target = _target(labels.get("trivy-operator.resource.kind"), name, meta.get("namespace"))
    return _owner(target, owners) if target else None


def _scanner_version(read: Read, report: dict[str, Any]) -> str:
    version = _matching(_VERSION, (report.get("scanner") or {}).get("version"))
    read.versions[version or "version not reported"] += 1
    return version


def trivy_vulnerabilities(read: Read, obj: dict[str, Any], owners: Owners) -> None:
    report = obj.get("report") or {}
    target = _trivy_target(obj, owners)
    artifact, registry = report.get("artifact") or {}, report.get("registry") or {}
    repository = artifact.get("repository")
    if target is None or not isinstance(repository, str):
        read.skipped += 1
        return
    server = registry.get("server")
    image = f"{server}/{repository}" if isinstance(server, str) and server else repository
    if artifact.get("tag"):
        image += f":{artifact['tag']}"
    elif artifact.get("digest"):
        image += f"@{artifact['digest']}"
    if not _IMAGE.match(image):
        read.skipped += 1
        return
    version = _scanner_version(read, report)
    found = {(v.image, v.id, v.package): v for v in read.result.vulnerabilities}
    for v in report.get("vulnerabilities") or []:
        cve, package = (
            _matching(_ID, v.get("vulnerabilityID")),
            _matching(_PACKAGE, v.get("resource")),
        )
        if not cve or not package:
            read.skipped += 1
            continue
        known = found.get((image, cve, package))
        if known is None:
            if len(found) >= MAX_VULNERABILITIES:
                break
            link = v.get("primaryLink")
            known = found[(image, cve, package)] = Vulnerability(
                image=image,
                id=cve,
                package=package,
                installed=text(v.get("installedVersion"), 100),
                fixed=text(v.get("fixedVersion"), 100) or None,
                severity=severity_of(v.get("severity")),
                title=text(v.get("title"), 300),
                url=link if isinstance(link, str) and link.startswith("https://") else None,
                scanners=[Scanner(tool="trivy-operator", version=version)],
            )
        if target not in known.workloads:
            known.workloads.append(target)
    read.result.vulnerabilities = list(found.values())


def trivy_checks(read: Read, obj: dict[str, Any], owners: Owners) -> None:
    report = obj.get("report") or {}
    target = _trivy_target(obj, owners)
    if target is None:
        read.skipped += 1
        return
    version = _scanner_version(read, report)
    for c in report.get("checks") or []:
        if c.get("success") is not False or len(read.result.findings) >= MAX_FINDINGS:
            continue
        check_id = trivy_report.normalize_id(_matching(_ID, c.get("checkID")))
        if not check_id:
            read.skipped += 1
            continue
        title = text(c.get("title"), 200) or check_id
        messages = " ".join(text(m, 500) for m in (c.get("messages") or [])[:5])
        read.result.findings.append(
            Finding(
                key=f"trivy-operator:{check_id}:{target.ref}",
                title=title,
                severity=severity_of(c.get("severity")),
                category=trivy_report.category(check_id, target),
                target=target,
                checks=[Check(tool="trivy-operator", id=check_id, name=title, version=version)],
                description=" ".join(x for x in (text(c.get("description"), 1000), messages) if x),
                remediation=text(c.get("remediation"), 1000),
            )
        )


# --- Policy reports (Kyverno and others) ----------------------------------------------------------

POLICY_GROUPS = {
    "wgpolicyk8s.io": ("policyreports", "clusterpolicyreports"),
    "openreports.io": ("reports", "clusterreports"),
}
# A report gives a severity or not. Without one, what the policy does about it says how much its
# authors mind: a failure is medium, a warning low.
_RESULT_SEVERITY: dict[str, Severity] = {"fail": "medium", "warn": "low"}


def policy_results(
    read: Read, obj: dict[str, Any], owners: Owners, versions: dict[str, str]
) -> None:
    namespace = (obj.get("metadata") or {}).get("namespace") or None
    scope = obj.get("scope") if isinstance(obj.get("scope"), dict) else None
    seen = {f.key for f in read.result.findings}
    for r in obj.get("results") or []:
        if not isinstance(r, dict) or r.get("result") not in _RESULT_SEVERITY:
            continue
        policy, rule = _matching(_ID, r.get("policy")), _matching(_ID, r.get("rule"))
        if not policy:
            read.skipped += 1
            continue
        by = _matching(_NAME, r.get("source")).lower()[:40]
        version = versions.get(by, "")
        read.versions[f"{by} {version}".strip() if by else "version not reported"] += 1
        raw = r.get("severity")
        severity = (
            severity_of(raw)
            if raw in ("critical", "high", "medium", "low")
            else ("low" if raw == "info" else _RESULT_SEVERITY[r["result"]])
        )
        resources = r.get("resources") or r.get("subjects") or ([scope] if scope else [])
        for res in resources[:50]:
            if not isinstance(res, dict):
                continue
            # A report in a namespace speaks about that namespace only.
            inside = res.get("namespace") or None
            if namespace is not None and inside not in (None, namespace):
                read.skipped += 1
                continue
            target = _target(res.get("kind"), res.get("name"), namespace or inside)
            if target is None:
                read.skipped += 1
                continue
            target = _owner(target, owners)
            check = f"{policy}/{rule}" if rule else policy
            key = f"policy-report:{check}:{target.ref}"
            if key in seen or len(seen) >= MAX_FINDINGS:
                continue
            seen.add(key)
            does = "only warns about it" if r["result"] == "warn" else "reports it as a failure"
            read.result.findings.append(
                Finding(
                    key=key,
                    title=f"Breaks the policy {policy}",
                    severity=severity,
                    category="policy",
                    target=target,
                    checks=[
                        Check(tool="policy-report", id=check, name=policy, version=version, by=by)
                    ],
                    description=text(r.get("message"), 1000),
                    remediation=f"{_FIX_POLICY} The policy {does}.",
                )
            )


# --- Kubescape operator ---------------------------------------------------------------------------

KUBESCAPE_GROUP = "spdx.softwarecomposition.kubescape.io"


def kubescape_scan(read: Read, obj: dict[str, Any], owners: Owners, version: str) -> None:
    meta = obj.get("metadata") or {}
    labels = meta.get("labels") or {}
    kind = _KINDS.get(str(labels.get("kubescape.io/workload-kind") or "").lower(), "")
    target = _target(kind, labels.get("kubescape.io/workload-name"), meta.get("namespace"))
    controls = (obj.get("spec") or {}).get("controls")
    if target is None or not isinstance(controls, dict):
        read.skipped += 1
        return
    target = _owner(target, owners)
    read.versions[version or "version not reported"] += 1
    for cid, c in controls.items():
        if not isinstance(c, dict) or (c.get("status") or {}).get("status") != "failed":
            continue
        if (c.get("status") or {}).get("subStatus") == "w/exceptions":
            continue
        control = _matching(_ID, cid)
        if not control or len(read.result.findings) >= MAX_FINDINGS:
            continue
        name = text(c.get("name"), 200) or control
        fixes: list[FixPath] = []
        for rule in (c.get("rules") or [])[:20]:
            for path in (rule.get("paths") or [])[:20] if isinstance(rule, dict) else []:
                fix = path.get("fixPath") or {} if isinstance(path, dict) else {}
                where = _matching(_FIELD, fix.get("path"))
                if where:
                    value = _matching(_VALUE, str(fix.get("value", "")))
                    fixes.append(FixPath(path=where, value="" if value == "YOUR_VALUE" else value))
        read.result.findings.append(
            Finding(
                key=f"kubescape-operator:{control}:{target.ref}",
                title=name,
                severity=severity_of((c.get("severity") or {}).get("severity")),
                category=kubescape_report._category(control, target),
                target=target,
                checks=[Check(tool="kubescape-operator", id=control, name=name, version=version)],
                fixes=fixes,
            )
        )


# --- Reading --------------------------------------------------------------------------------------


def _list(
    api: ApiClient, read: Read, group: str, version: str, resource: str
) -> list[dict[str, Any]]:
    """Every object of one kind, in pages, up to the limit. What cannot be read is a note."""
    items: list[dict[str, Any]] = []
    token = ""
    try:
        path = resource_path(group, version, resource)
        while True:
            query = [("limit", str(PAGE))] + ([("continue", token)] if token else [])
            page = get_json(api, path, query)
            items += [o for o in page.get("items") or [] if isinstance(o, dict)]
            token = (page.get("metadata") or {}).get("continue") or ""
            if not token:
                break
            if len(items) >= MAX_OBJECTS:
                read.notes.append(f"Only the first {MAX_OBJECTS} {resource} were read")
                break
    except InvalidPathError:
        return []
    except ApiException as exc:
        if exc.status in (401, 403):
            read.notes.append(
                f"KubeiQ may not read {resource}. Update KubeiQ's read-only role to include them"
            )
        elif exc.status != 404:
            read.notes.append(f"The {resource} could not be read")
    read.objects += len(items)
    return items


def owners(api: ApiClient) -> Owners:
    """ReplicaSet -> Deployment and Job -> CronJob, from the objects' metadata only."""
    found: Owners = {}
    for group, resource, kind in (("apps", "replicasets", "ReplicaSet"), ("batch", "jobs", "Job")):
        try:
            page = get_json(
                api,
                resource_path(group, "v1", resource),
                [("limit", str(MAX_OWNERS))],
                METADATA_LIST,
            )
        except (ApiException, InvalidPathError) as exc:
            logger.debug("Could not read the owners of {}: {}", resource, exc)
            continue
        for item in page.get("items") or []:
            meta = item.get("metadata") or {}
            owner = next(
                (o for o in meta.get("ownerReferences") or [] if o.get("controller")), None
            )
            target = _target(
                (owner or {}).get("kind"), (owner or {}).get("name"), meta.get("namespace")
            )
            if target and meta.get("name") and meta.get("namespace"):
                found[(kind, meta["namespace"], meta["name"])] = target
    return found


def installed_version(api: ApiClient, selector: str) -> str:
    """The version its own Deployment says, for tools whose reports do not name one."""
    try:
        page = get_json(
            api,
            resource_path("apps", "v1", "deployments"),
            [("labelSelector", selector), ("limit", "5")],
            METADATA_LIST,
        )
    except (ApiException, InvalidPathError):
        return ""
    for item in page.get("items") or []:
        labels = (item.get("metadata") or {}).get("labels") or {}
        if version := _matching(_VERSION, labels.get("app.kubernetes.io/version")):
            return version
    return ""


def _served(groups: list[dict[str, Any]], group: str) -> str | None:
    for g in groups:
        if g.get("name") == group:
            return str((g.get("preferredVersion") or {}).get("version") or "") or None
    return None


def _timed(read: Read, work: Callable[[], None]) -> Read:
    started = time.monotonic()
    work()
    read.seconds = time.monotonic() - started
    return read


def collect(api: ApiClient) -> list[Read]:
    """One entry for each kind of report the cluster has. An empty list: it has none."""
    try:
        groups = get_json(api, "/apis").get("groups") or []
    except ApiException as exc:
        logger.debug("Could not see which reports the cluster has: {}", exc)
        return []
    reads: list[Read] = []
    by_owner: Owners | None = None

    def known() -> Owners:
        nonlocal by_owner
        if by_owner is None:
            by_owner = owners(api)
        return by_owner

    if version := _served(groups, TRIVY_GROUP):
        read = Read(tool="trivy-operator")

        def trivy(version: str = version) -> None:
            for obj in _list(api, read, TRIVY_GROUP, version, "vulnerabilityreports"):
                trivy_vulnerabilities(read, obj, known())
            for resource in _TRIVY_CHECKS:
                for obj in _list(api, read, TRIVY_GROUP, version, resource):
                    trivy_checks(read, obj, known())

        reads.append(_timed(read, trivy))

    policy = [(g, v) for g in POLICY_GROUPS if (v := _served(groups, g))]
    if policy:
        read = Read(tool="policy-report")

        def reports() -> None:
            versions = {"kyverno": installed_version(api, "app.kubernetes.io/part-of=kyverno")}
            for group, served in policy:
                for resource in POLICY_GROUPS[group]:
                    for obj in _list(api, read, group, served, resource):
                        policy_results(read, obj, known(), versions)

        reads.append(_timed(read, reports))

    if version := _served(groups, KUBESCAPE_GROUP):
        read = Read(tool="kubescape-operator")

        def kubescape(version: str = version) -> None:
            installed = installed_version(api, "app.kubernetes.io/name=kubescape")
            gets = 0
            for obj in _list(api, read, KUBESCAPE_GROUP, version, "workloadconfigurationscans"):
                meta = obj.get("metadata") or {}
                # Its storage can list the objects without their content.
                if not (obj.get("spec") or {}).get("controls"):
                    if gets >= MAX_GETS:
                        continue
                    gets += 1
                    try:
                        obj = get_json(
                            api,
                            resource_path(
                                KUBESCAPE_GROUP,
                                version,
                                "workloadconfigurationscans",
                                meta.get("namespace"),
                                meta.get("name"),
                            ),
                        )
                    except (ApiException, InvalidPathError):
                        read.skipped += 1
                        continue
                kubescape_scan(read, obj, known(), installed)
            if gets >= MAX_GETS:
                read.notes.append(f"Only the first {MAX_GETS} configuration scans were read")

        reads.append(_timed(read, kubescape))
    return [r for r in reads if r.objects or r.notes]
