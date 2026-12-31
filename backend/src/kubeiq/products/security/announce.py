"""One message for each scan that found something new and critical: how many, and the first few.
Never one per finding. Where it goes, and whether, is decided under Notifications."""

from kubeiq.notifications.engine import link
from kubeiq.notifications.models import Alert
from kubeiq.notifications.plain import plain_name
from kubeiq.products.security.models import Finding, ScanResult, Vulnerability

SHOWN = 3
RULE = "security.new"


def _count(n: int, one: str, more: str) -> str:
    return f"{n} new {one if n == 1 else more}"


def _finding(f: Finding) -> str:
    where = f" in {f.target.namespace}" if f.target.namespace else ""
    return f"{plain_name(f.title)}: {f.target.kind} {plain_name(f.target.name)}{where}"


def _vulnerability(v: Vulnerability) -> str:
    return plain_name(f"{v.id} in {v.package}, {v.image}: fixed in {v.fixed}", 160)


def message(scan_id: str, cluster_id: str, cluster: str, result: ScanResult) -> Alert | None:
    findings = [
        f for f in result.findings if f.new and f.severity == "critical" and f.accepted is None
    ]
    # The same CVE and package in several images is one thing to fix.
    fixable = list(
        {
            (v.id, v.package): v
            for v in reversed(result.vulnerabilities)
            if v.new and v.severity == "critical" and v.fixed and v.accepted is None
        }.values()
    )[::-1]
    if not findings and not fixable:
        return None
    counts = []
    if findings:
        counts.append(_count(len(findings), "critical finding", "critical findings"))
    if fixable:
        counts.append(
            _count(
                len(fixable),
                "critical vulnerability with a fix",
                "critical vulnerabilities with a fix",
            )
        )
    lines = [_finding(f) for f in findings[:SHOWN]] + [_vulnerability(v) for v in fixable[:SHOWN]]
    if left := len(findings) + len(fixable) - len(lines):
        lines.append(f"And {left} more")
    return Alert(
        key=f"{RULE}:{scan_id}",
        rule="security.new",
        cluster_id=cluster_id,
        cluster=cluster,
        title=f"Security scan of {cluster}: {' and '.join(counts)}",
        text="\n".join(lines),
        link=link(f"/security?cluster={cluster_id}#{'new' if findings else 'new-vulnerabilities'}"),
    )
