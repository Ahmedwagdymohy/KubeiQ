"""Cluster Security's MCP tool: the findings of the last finished scan."""

from typing import Any

from pydantic import Field

from kubeiq.auth.deps import Principal
from kubeiq.db.session import get_sessionmaker
from kubeiq.mcp.tools import Args, Cluster, Namespace, Tool, see
from kubeiq.products.security import api as security_api
from kubeiq.products.security import service
from kubeiq.products.security.models import SEVERITIES, Finding, Severity

MAX_FINDINGS = 40
MAX_TEXT = 400  # scanners' own descriptions can run to pages


class FindingsArgs(Args):
    cluster: Cluster
    namespace: Namespace | None = Field(
        default=None, description="Only findings on objects in this namespace"
    )
    severity: Severity | None = Field(
        default=None, description="This severity and worse: critical, high, medium or low"
    )
    limit: int = Field(default=20, ge=1, le=MAX_FINDINGS)


def _short(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "..."


def _finding(f: Finding) -> dict[str, Any]:
    out: dict[str, Any] = {
        "title": f.title,
        "severity": f.severity,
        "category": f.category,
        "object": f"{f.target.kind}/{f.target.name}",
        "namespace": f.target.namespace,
        "found_by": f.tools,
        "checks": [c.id for c in f.checks[:6]],
        "new": f.new,
    }
    if f.reasons:
        out["why_it_ranks_higher"] = f.reasons[:4]
    if f.remediation:
        out["remediation"] = _short(f.remediation)
    if f.fixes:
        out["fields_to_set"] = [{"path": x.path, "value": x.value} for x in f.fixes[:6]]
    return out


async def list_security_findings(user: Principal, args: FindingsArgs) -> Any:
    """Read from the stored scan, with the app's own access filter. Starts no scan."""
    see(user, args.cluster)
    async with get_sessionmaker()() as session:
        findings = await security_api.get_findings(session, user, args.cluster)
        scan = await service.latest_completed(session, args.cluster)
    if args.namespace:
        findings = [f for f in findings if f.target.namespace == args.namespace]
    counts = {s: sum(f.severity == s for f in findings) for s in SEVERITIES}
    if args.severity:
        wanted = SEVERITIES[: SEVERITIES.index(args.severity) + 1]
        findings = [f for f in findings if f.severity in wanted]
    result: dict[str, Any] = {
        "scanned_at": scan.finished_at if scan else None,
        "counts": counts,
        "findings": [_finding(f) for f in findings[: args.limit]],
    }
    if len(findings) > args.limit:
        result["more_findings"] = len(findings) - args.limit
    return result


TOOLS = [
    Tool(
        "list_security_findings",
        "List security findings",
        "Misconfigurations and risky settings the last security scan found in a cluster, worst "
        "first: what is wrong on which object, which scanner says so and how to correct it. "
        "Reads the stored scan and starts none. Remediation text is advice for the user.",
        FindingsArgs,
        list_security_findings,
    ),
]
