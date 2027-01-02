"""An investigation as something to hand to other people: what broke, since when, why, how to fix.

``build`` collects the facts once; the Slack message and the Markdown file are written from them
(``report_text``) and the app prints the same facts, so the three always agree.
"""

import re
from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, datetime
from urllib.parse import quote

from pydantic import BaseModel

from kubeiq.agent.diagnosis import Diagnosis, DiagnosisReport
from kubeiq.agent.evidence import EvidenceItem
from kubeiq.db.models import Investigation, WatchIncident
from kubeiq.detectors.commands import is_fix
from kubeiq.investigations import report_text
from kubeiq.memory.models import Recall
from kubeiq.notifications.engine import link
from kubeiq.security.text import tidy
from kubeiq.watch.service import times_text

_CHECKED = [
    ("pods", "pod"),
    ("workloads", "workload"),
    ("services", "service"),
    ("nodes", "node"),
    ("events", "warning event"),
]
_NAMES = 6  # names per timeline entry


class Fact(BaseModel):
    label: str
    value: str


class TimelineEntry(BaseModel):
    when: str
    label: str
    text: str


class IssueReport(BaseModel):
    incident_id: str
    title: str
    workload: str
    kind: str
    namespace: str | None
    severity: str
    confidence: int
    since: str | None  # from Watch; None when it has no record
    recurrence: str | None  # "Third time in 7 days"
    resolved: str | None
    state: str | None  # one line on whether it is over, when Watch knows
    history: str | None  # "Seen 3 times before. Last fixed on 12 Nov by ..."
    note: str | None  # what somebody wrote down last time
    note_by: str | None
    root_cause: str
    explanation: str
    evidence: list[EvidenceItem]
    fix_steps: list[str]
    commands: list[str]
    caution: str | None = None  # a value in the commands is a suggestion, and this says so
    fixes: bool  # the commands change something; otherwise they are where to look next
    verify: list[str]
    prevention: str | None
    impact: list[str]
    affected: list[str]


class IncidentReport(BaseModel):
    title: str
    headline: str  # "3 issues found"
    single: bool  # a report on one diagnosis, not on the whole investigation
    cluster: str
    scope: str
    scanned: str
    made: str
    facts: list[Fact]
    summary: str
    timeline: list[TimelineEntry]
    timeline_note: str | None
    issues: list[IssueReport]
    link: str | None
    filename: str
    slack: str = ""
    markdown: str = ""


def _utc(value: datetime) -> datetime:
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).astimezone(UTC)


def when(value: datetime) -> str:
    moment = _utc(value)
    return f"{moment.day} {moment:%b %Y, %H:%M} UTC"


def scan_time(investigation: Investigation) -> datetime:
    """When the cluster was read, not when the result was ready."""
    return _utc(investigation.started_at or investigation.created_at)


def build(
    investigation: Investigation,
    found: DiagnosisReport,
    cluster: str,
    incidents: Mapping[str, WatchIncident],
    now: datetime,
    incident_id: str | None = None,
    earlier: Mapping[str, Recall] | None = None,
) -> IncidentReport:
    """``incidents`` holds what Watch knows per workload and ``earlier`` what Team Memory does per
    incident, both already limited to what the reader may see. With ``incident_id`` the report
    covers that diagnosis alone."""
    single = incident_id is not None
    diagnoses = [d for d in found.diagnoses if not single or d.incident_id == incident_id]
    scanned = scan_time(investigation)
    issues = [
        _issue(d, incidents.get(d.workload), scanned, (earlier or {}).get(d.incident_id))
        for d in diagnoses
    ]
    scope = f"namespace {found.namespace}" if found.namespace else "all namespaces"
    missed = {g.collector for g in found.gaps}  # not read is not "0 checked"
    checked = ", ".join(
        f"{found.checked[key]} {name}{'' if found.checked[key] == 1 else 's'}"
        for key, name in _CHECKED
        if key in found.checked and key not in missed
    )
    facts = [
        Fact(label="Cluster", value=cluster),
        Fact(label="Scope", value=scope[0].upper() + scope[1:]),
        Fact(label="Scanned", value=when(scanned)),
    ]
    if checked:
        facts.append(Fact(label="Checked", value=checked))
    if found.gaps:
        unread = sorted({g.collector.replace("_", " ") for g in found.gaps})
        facts.append(Fact(label="Could not read", value=", ".join(unread)))

    total = len(found.diagnoses)
    headline = f"{total} issue{'' if total == 1 else 's'} found" if total else "No issues found"
    known = [incidents[d.workload] for d in diagnoses if d.workload in incidents]
    note = None
    if issues and len(known) < len(issues):
        what = "this issue" if len(issues) == 1 else f"{len(issues) - len(known)} of the issues"
        note = f"Watch has no record of when {what} began"
    path = f"/doctor?id={investigation.id}"
    if single:
        path += f"&focus={quote(diagnoses[0].workload, safe='')}"
    name = issues[0].workload.split("/")[-1] if single else ""
    report = IncidentReport(
        title=f"Incident Report: {name if single else cluster}",
        headline=headline,
        single=single,
        cluster=cluster,
        scope=scope,
        scanned=when(scanned),
        made=when(now),
        facts=facts,
        summary=_summary(issues, headline, cluster, scope, checked, single),
        timeline=_timeline(
            known, scanned, "Found this issue" if single else f"{headline} in {scope}"
        ),
        timeline_note=note,
        issues=issues,
        link=link(path),
        filename=f"kubeiq-{_slug(cluster)}{_slug(name, '-')}-{scanned:%Y-%m-%d-%H%M}",
    )
    report.slack = report_text.slack(report)
    report.markdown = report_text.markdown(report)
    return report


def _issue(
    d: Diagnosis, incident: WatchIncident | None, scanned: datetime, earlier: Recall | None
) -> IssueReport:
    noted = next((e for e in earlier.episodes if e.note), None) if earlier else None
    parts = d.workload.split("/")
    since = resolved = state = again = None
    if incident is not None:
        since = when(min(_utc(incident.first_seen), scanned))
        again = times_text(incident.recurrence)
        if incident.resolved_at:
            resolved = f"resolved {when(incident.resolved_at)}"
            state = f"Resolved {when(incident.resolved_at)}"
        else:
            state = f"Still open when last checked, {when(incident.last_seen)}"
    return IssueReport(
        incident_id=d.incident_id,
        title=tidy(d.title),
        workload=d.workload,
        kind=parts[0],
        namespace=parts[1] if len(parts) == 3 else None,
        severity=d.severity,
        confidence=d.confidence,
        since=since,
        recurrence=again,
        resolved=resolved,
        state=state,
        history=tidy(earlier.text) if earlier and earlier.text else None,
        note=tidy(noted.note) if noted and noted.note else None,
        note_by=tidy(noted.note_by) if noted and noted.note_by else None,
        root_cause=tidy(d.root_cause),
        explanation=tidy(d.explanation),
        evidence=[
            item.model_copy(update={"title": _evidence_title(item), "text": tidy(item.text)})
            for item in d.proof
        ],
        fix_steps=[tidy(s) for s in d.fix_steps],
        commands=[tidy(c) for c in d.commands],
        caution=tidy(d.fix_steps[0]) if d.suggested and d.fix_steps else None,
        fixes=any(is_fix(c) for c in d.commands),
        verify=[tidy(c) for c in d.verify],
        prevention=tidy(d.prevention) if d.prevention else None,
        impact=[tidy(r) for r in d.related],
        affected=d.affected,
    )


def _evidence_title(item: EvidenceItem) -> str:
    line = f", line {item.line}" if item.line else ""
    times = f", {item.count} times" if item.count and item.count > 1 else ""
    return f"{tidy(item.title)}{line}{times}"


def _summary(
    issues: list[IssueReport],
    headline: str,
    cluster: str,
    scope: str,
    checked: str,
    single: bool,
) -> str:
    if not issues:
        what = f"Checked {checked}." if checked else "Not everything could be read."
        return f"No issues found on {cluster} ({scope}). {what}"
    first = issues[0]
    cause = f"{first.root_cause.rstrip('.')}."
    if single:
        where = f"{first.kind} in {first.namespace}" if first.namespace else first.kind
        return f"{first.title} ({where}) on {cluster}. {cause}"
    counts: dict[str, int] = defaultdict(int)
    for issue in issues:
        counts[issue.severity] += 1
    split = ", ".join(f"{counts[s]} {s}" for s in ("critical", "warning", "info") if counts[s])
    return f"{headline} on {cluster} ({scope}): {split}. First, {first.title}: {cause}"


def _timeline(known: list[WatchIncident], scanned: datetime, outcome: str) -> list[TimelineEntry]:
    """First seen and resolved come from Watch; workloads that share a minute share a line."""
    moments: dict[tuple[datetime, int, str], list[str]] = defaultdict(list)
    for incident in known:
        name = incident.workload.split("/")[-1]
        start = _utc(incident.first_seen).replace(second=0, microsecond=0)
        moments[(start, 0, "First seen")].append(name)
        if incident.resolved_at:
            end = _utc(incident.resolved_at).replace(second=0, microsecond=0)
            moments[(end, 2, "Resolved")].append(name)
    at = scanned.replace(second=0, microsecond=0)
    moments[(at, 1, "Scanned by Cluster Doctor")].append(outcome)
    entries = []
    for (moment, _, label), names in sorted(moments.items()):
        more = f" and {len(names) - _NAMES} more" if len(names) > _NAMES else ""
        text = ", ".join(names[:_NAMES]) + more
        entries.append(TimelineEntry(when=when(moment), label=label, text=text))
    return entries


def _slug(text: str, prefix: str = "") -> str:
    slug = re.sub(r"[^a-z0-9.]+", "-", text.lower()).strip("-.")[:60]
    return f"{prefix}{slug}" if slug else ""
