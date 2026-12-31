"""What is new and what is gone since the scan before.

A scan is only as good as what its scanners could look at, so "new" is said only when it is
certain: the same scanner, in the same version, looked before and did not report it. Each scanner is
compared with the last scan in which it worked, so one that failed last night neither floods today's
list nor hides what appeared meanwhile. What cannot be compared is named, never counted.
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.db.models import DEFAULT_ORG, SecurityItem, SecurityScan
from kubeiq.products.security.models import (
    SEVERITIES,
    Comparison,
    Finding,
    FixedItem,
    ScanResult,
    Target,
    ToolRun,
    Vulnerability,
)

NAMES = {
    "trivy": "Trivy",
    "kubescape": "Kubescape",
    "kubeiq": "KubeiQ's network checks",
    "gatekeeper": "Gatekeeper",
    "kube-bench": "kube-bench",
    "trivy-operator": "Trivy Operator",
    "policy-report": "The policy reports",
    "kubescape-operator": "The Kubescape operator",
}
# These read the cluster themselves and say in their notes what they could not read. Other notes
# than last time mean that they saw more, or less, not that the cluster changed.
_READERS = {
    "kubeiq",
    "gatekeeper",
    "kube-bench",
    "trivy-operator",
    "policy-report",
    "kubescape-operator",
}
Pair = tuple[str, str, str]  # the object, the scanner, its check


@dataclass
class Before:
    """One earlier scan, in full."""

    at: datetime
    runs: dict[str, ToolRun]
    findings: list[Finding] = field(default_factory=list)
    vulnerabilities: list[Vulnerability] = field(default_factory=list)
    controls: set[str] = field(default_factory=set)  # the framework controls it evaluated
    workloads: set[str] = field(default_factory=set)  # every workload it saw
    images_failed: set[str] = field(default_factory=set)
    nodes: set[str] = field(default_factory=set)  # with a usable kube-bench result


@dataclass
class Change:
    comparison: Comparison
    findings: set[str] = field(default_factory=set)  # keys of the new findings
    # The new vulnerabilities: image, id, package and the workload it is new in.
    vulnerabilities: set[tuple[str, str, str, str]] = field(default_factory=set)
    fixed: list[FixedItem] = field(default_factory=list)


async def load(session: AsyncSession, cluster_id: str, runs: Sequence[ToolRun]) -> list[Before]:
    """The earlier scans to compare with, newest first: for each scanner of this scan the last one
    in which it worked. Usually that is one scan."""
    rows = await session.scalars(
        select(SecurityScan)
        .where(
            SecurityScan.org_id == DEFAULT_ORG,
            SecurityScan.cluster_id == cluster_id,
            SecurityScan.status == "completed",
            SecurityScan.detailed.is_(True),
        )
        .order_by(SecurityScan.started_at.desc())
    )
    scans = [(scan, _runs(scan.summary or {})) for scan in rows.all()]
    if not scans:
        return []
    wanted = {scans[0][0].id}
    for run in runs:
        wanted |= {
            next((s.id for s, old in scans if run.tool in old and old[run.tool].ok), scans[0][0].id)
        }
    return [await _read(session, scan, old) for scan, old in scans if scan.id in wanted]


def _runs(summary: dict[str, Any]) -> dict[str, ToolRun]:
    return {t["tool"]: ToolRun.model_validate(t) for t in summary.get("tools") or []}


async def _read(session: AsyncSession, scan: SecurityScan, runs: dict[str, ToolRun]) -> Before:
    summary = scan.summary or {}
    before = Before(
        at=scan.started_at,
        runs=runs,
        images_failed={i["image"] for i in summary.get("images_failed") or []},
        nodes={n["name"] for n in (summary.get("nodes") or {}).get("nodes") or [] if _usable(n)},
    )
    rows = await session.execute(
        select(SecurityItem.type, SecurityItem.data).where(SecurityItem.scan_id == scan.id)
    )
    for kind, data in rows.all():
        if kind == "finding":
            before.findings.append(Finding.model_validate(data))
        elif kind == "vulnerability":
            before.vulnerabilities.append(Vulnerability.model_validate(data))
        elif kind == "control":
            before.controls.add(data["id"])
        elif kind == "coverage":
            before.workloads.add(_ref(data["kind"], data["name"], data["namespace"]))
    return before


def _usable(node: dict[str, Any]) -> bool:
    return node.get("state") == "ok"


def _ref(kind: str, name: str, namespace: str | None) -> str:
    return Target(kind=kind, name=name, namespace=namespace).ref


def _base(tool: str, scans: Sequence[Before]) -> Before | None:
    return next((s for s in scans if tool in s.runs and s.runs[tool].ok), None)


def _why_not(run: ToolRun, base: Before | None) -> str | None:
    """Why this scanner's results cannot be compared, in plain words."""
    name = NAMES.get(run.tool, run.tool)
    if not run.ok:
        return f"{name} did not finish this time, so nothing is said about what it would have found"
    if base is None:
        return f"{name} had not worked in an earlier scan, so what it found is not called new"
    old = base.runs[run.tool]
    if old.version != run.version:
        what = "KubeiQ" if run.tool == "kubeiq" else name
        return f"{what} was updated since the scan before, so its results are not compared"
    if run.tool in _READERS and old.notes != run.notes:
        return f"{name} could not read the same things as before, so its results are not compared"
    return None


def _pairs(findings: Iterable[Finding]) -> set[Pair]:
    return {(f.target.ref, c.tool, c.id) for f in findings for c in f.checks}


def compare(
    result: ScanResult, runs: Sequence[ToolRun], scans: Sequence[Before], nodes: set[str]
) -> Change:
    """``scans`` are the earlier ones (``load``), ``nodes`` those with a kube-bench result now."""
    if not scans:
        return Change(Comparison(state="first"))
    bases: dict[str, Before] = {}
    notes: list[str] = []
    for run in runs:
        base = _base(run.tool, scans)
        if why := _why_not(run, base):
            notes.append(why)
        elif base is not None:
            bases[run.tool] = base
    change = Change(
        Comparison(state="compared" if bases else "none", since=scans[0].at, notes=notes)
    )
    if not bases:
        return change
    both = nodes & (bases["kube-bench"].nodes if "kube-bench" in bases else set())
    _findings(change, result, runs, scans, bases, both)
    if "trivy" in bases:
        _vulnerabilities(change, result, bases["trivy"])
    return change


def _findings(
    change: Change,
    result: ScanResult,
    runs: Sequence[ToolRun],
    scans: Sequence[Before],
    bases: dict[str, Before],
    nodes: set[str],
) -> None:
    seen = {pair for scan in scans for pair in _pairs(scan.findings)}
    rules: dict[str, str | None] = {r.tool: r.rules for r in runs}
    # A scanner's rules are downloaded and can change without the scanner. A check it never
    # reported before may then be a new check, not a new problem.
    known: dict[str, set[str] | None] = {}
    fresh_checks: set[tuple[str, str]] = set()
    for tool, base in bases.items():
        old = base.runs[tool].rules
        changed = old is not None and rules.get(tool) is not None and old != rules[tool]
        known[tool] = (
            {c.id for f in base.findings for c in f.checks if c.tool == tool} | base.controls
            if changed
            else None
        )

    def counts(tool: str, check: str) -> bool:
        if tool not in bases:
            return False
        if (ids := known[tool]) is not None and check not in ids:
            fresh_checks.add((tool, check))
            return False
        return True

    def comparable(target: Target) -> bool:
        return target.kind != "Node" or target.name in nodes

    for f in result.findings:
        pairs = [(f.target.ref, c.tool, c.id) for c in f.checks]
        if any(p in seen for p in pairs) or not comparable(f.target):
            continue
        if any(counts(c.tool, c.id) for c in f.checks):
            change.findings.add(f.key)
    if fresh_checks:
        names = sorted({NAMES.get(tool, tool) for tool, _ in fresh_checks})
        change.comparison.notes.append(
            f"{' and '.join(names)} got new rules since the scan before. What the added rules "
            "found is not called new"
        )

    now = _pairs(result.findings)
    gone: dict[str, FixedItem] = {}
    for scan in scans:
        for f in scan.findings:
            tools = {c.tool for c in f.checks}
            if not tools or any(bases.get(tool) is not scan for tool in tools):
                continue  # one of them did not look this time, so it may still be there
            if not comparable(f.target) or any(
                (f.target.ref, c.tool, c.id) in now for c in f.checks
            ):
                continue
            gone[f.key] = FixedItem(
                kind="finding", title=f.title, severity=f.severity, target=f.target
            )
    change.fixed += gone.values()


def _by_workload(found: Iterable[Vulnerability]) -> dict[str, set[tuple[str, str]]]:
    result: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for v in found:
        for w in v.workloads:
            result[w.ref].add((v.id, v.package))
    return result


def _vulnerabilities(change: Change, result: ScanResult, base: Before) -> None:
    """By workload, not by image: the same CVE in the next version of an image is not new, and one
    published yesterday for an image that did not change is."""
    before, now = _by_workload(base.vulnerabilities), _by_workload(result.vulnerabilities)
    failed_now = {i.image for i in result.images_failed}
    here = {_ref(w.kind, w.name, w.namespace) for w in result.coverage}
    unsure = 0
    for v in result.vulnerabilities:
        if v.scanners and all(s.tool != "trivy" for s in v.scanners):
            continue  # only a report in the cluster says it: Trivy did not look, before or now
        for w in v.workloads:
            if (v.id, v.package) in before.get(w.ref, ()):
                continue
            # Its image was not scanned last time, or may be one of those that were not.
            if v.image in base.images_failed or (
                base.images_failed and w.ref in base.workloads and w.ref not in before
            ):
                unsure += 1
                continue
            change.vulnerabilities.add((v.image, v.id, v.package, w.ref))
    if unsure:
        change.comparison.notes.append(
            "Some images could not be scanned before. Their vulnerabilities are not called new"
        )
    gone: dict[str, list[Vulnerability]] = defaultdict(list)
    targets: dict[str, Target] = {}
    for v in base.vulnerabilities:
        for w in v.workloads:
            if (v.id, v.package) in now.get(w.ref, ()) or v.image in failed_now:
                continue
            if failed_now and w.ref in here and w.ref not in now:
                continue
            gone[w.ref].append(v)
            targets[w.ref] = w
    for ref, found in gone.items():
        ids = {(v.id, v.package) for v in found}
        worst = min((v.severity for v in found), key=SEVERITIES.index)
        change.fixed.append(
            FixedItem(
                kind="vulnerabilities",
                title=f"{len(ids)} {'vulnerability' if len(ids) == 1 else 'vulnerabilities'}",
                severity=worst,
                target=targets[ref],
            )
        )
