"""The evidence itself: numbers and records KubeiQ already has, read from its own database.

Nothing here calls a cluster or a model, so a pack is the same whoever exports it and can be
made while a cluster is down. Every block says where it comes from and how fresh it is.
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.db.models import (
    DEFAULT_ORG,
    AuditEvent,
    AutofixRun,
    Investigation,
    SecurityScan,
    SupplyCheck,
    SupplySigner,
    User,
    VexStatement,
)
from kubeiq.security.redaction import redact
from kubeiq_ee.audit import retention
from kubeiq_ee.evidence.mapping import Source

MAX_ROWS = 500


class Evidence(BaseModel):
    """One block of evidence. ``found`` is false when KubeiQ holds nothing for it yet."""

    source: Source
    title: str
    found: bool
    summary: str
    facts: dict[str, Any] = {}
    rows: list[dict[str, Any]] = []  # also written as <source>.csv
    how: str  # where it comes from, so an auditor can ask for it again


async def _latest_scans(session: AsyncSession) -> list[SecurityScan]:
    """The newest completed scan of each cluster."""
    newest = (
        select(SecurityScan.cluster_id, func.max(SecurityScan.started_at).label("at"))
        .where(SecurityScan.org_id == DEFAULT_ORG, SecurityScan.status == "completed")
        .group_by(SecurityScan.cluster_id)
        .subquery()
    )
    query = select(SecurityScan).join(
        newest,
        (SecurityScan.cluster_id == newest.c.cluster_id) & (SecurityScan.started_at == newest.c.at),
    )
    return list((await session.execute(query.where(SecurityScan.org_id == DEFAULT_ORG))).scalars())


def _scan_row(scan: SecurityScan, key: str) -> dict[str, Any]:
    summary = scan.summary or {}
    counts = summary.get(key) or {}
    tools = ", ".join(f"{t.get('tool')} {t.get('version')}" for t in summary.get("tools") or [])
    return {
        "cluster": scan.cluster_id,
        "scanned_at": scan.finished_at or scan.started_at,
        "critical": counts.get("critical", 0),
        "high": counts.get("high", 0),
        "medium": counts.get("medium", 0),
        "low": counts.get("low", 0),
        "scanners": tools,
    }


async def vulnerabilities(session: AsyncSession) -> Evidence:
    scans = await _latest_scans(session)
    rows = []
    for scan in scans:
        summary = scan.summary or {}
        use = summary.get("in_use") or {}
        rows.append(
            _scan_row(scan, "vulnerabilities")
            | {
                "with_a_fix": summary.get("fixable", 0),
                "images": summary.get("images", 0),
                "images_not_scanned": len(summary.get("images_failed") or []),
                "loaded_at_runtime": use.get("loaded") if use.get("state") == "ready" else None,
            }
        )
    worst = sum(r["critical"] + r["high"] for r in rows)
    return Evidence(
        source="vulnerabilities",
        title="Known vulnerabilities in running images",
        found=bool(rows),
        summary=(
            f"{len(rows)} clusters scanned; {worst} critical or high vulnerabilities in the "
            "images they run"
            if rows
            else "No cluster has been scanned yet"
        ),
        facts={"clusters": len(rows), "critical_or_high": worst},
        rows=rows,
        how="Cluster Security, Vulnerabilities: the newest completed scan of each cluster (Trivy)",
    )


async def hardening(session: AsyncSession) -> Evidence:
    scans = await _latest_scans(session)
    rows = []
    for scan in scans:
        frameworks = (scan.summary or {}).get("frameworks") or []
        scores = "; ".join(f"{f.get('name')} {f.get('score')}" for f in frameworks)
        rows.append(_scan_row(scan, "findings") | {"framework_scores": scores})
    return Evidence(
        source="hardening",
        title="Configuration findings and framework scores",
        found=bool(rows),
        summary=(
            f"{len(rows)} clusters checked against NSA-CISA, MITRE ATT&CK and CIS"
            if rows
            else "No cluster has been scanned yet"
        ),
        facts={"clusters": len(rows)},
        rows=rows,
        how="Cluster Security, Findings and Compliance: the newest completed scan of each "
        "cluster (Kubescape, Trivy)",
    )


async def secrets(session: AsyncSession) -> Evidence:
    scans = await _latest_scans(session)
    refused = sum(sum(((s.summary or {}).get("refused") or {}).values()) for s in scans)
    return Evidence(
        source="secrets",
        title="Handling of secrets",
        found=True,
        summary="KubeiQ never reads the value of a Kubernetes Secret, and masks secrets in "
        "logs before anything is stored or sent to a model",
        facts={
            # A statement about how KubeiQ is built, not a count of anything: it has no code
            # path that reads a Secret's value, so there is nothing to measure.
            "secret_values": "never read, by design (not a measurement)",
            "scanner_requests_refused": refused,
            "stored_credentials": "encrypted at rest, write-only through the API",
        },
        how="By design (ADR 0009, 0016): Secrets are read as metadata only; scanners run behind "
        "a proxy that refuses Secrets and every write. The count is what the proxy refused "
        "during the newest scans",
    )


async def activity(session: AsyncSession, since: datetime, until: datetime) -> Evidence:
    window = (
        AuditEvent.org_id == DEFAULT_ORG,
        AuditEvent.created_at >= since,
        AuditEvent.created_at < until,
    )
    total = (await session.execute(select(func.count()).where(*window))).scalar_one()
    by_action = await session.execute(
        select(
            AuditEvent.action,
            func.count(),
            func.sum(case((AuditEvent.ok.is_(False), 1), else_=0)),
        )
        .where(*window)
        .group_by(AuditEvent.action)
        .order_by(func.count().desc())
        .limit(MAX_ROWS)
    )
    rows = [
        {"action": action, "events": count, "refused_or_failed": int(failed or 0)}
        for action, count, failed in by_action
    ]
    first = (
        await session.execute(
            select(func.min(AuditEvent.created_at)).where(AuditEvent.org_id == DEFAULT_ORG)
        )
    ).scalar_one()
    kept = (await retention.load(session)).days
    return Evidence(
        source="activity",
        title="Activity log",
        found=total > 0,
        summary=f"{total} recorded actions in the period, by {len(rows)} kinds of action",
        facts={
            "events_in_period": total,
            "oldest_record": first,
            "kept_for_days": kept if kept else "for ever",
        },
        rows=rows,
        how="Settings, Activity: every sign-in, settings change and cluster change, allowed or "
        "refused. The full log is exported there as CSV or JSON",
    )


async def access(session: AsyncSession) -> Evidence:
    users = list((await session.execute(select(User).where(User.org_id == DEFAULT_ORG))).scalars())
    ways: dict[str, int] = {}
    for user in users:
        ways[user.auth_provider] = ways.get(user.auth_provider, 0) + 1
    rows = [{"sign_in": way, "users": count} for way, count in sorted(ways.items())]
    local = ways.get("password", 0)
    return Evidence(
        source="access",
        title="Access to KubeiQ",
        found=bool(users),
        summary=f"{len(users)} users; {local} sign in with a password kept in KubeiQ, "
        f"{len(users) - local} through an identity provider",
        facts={"users": len(users), "admins": sum(1 for u in users if u.role == "admin")},
        rows=rows,
        how="Settings, Users and Projects. Cluster access is read-only unless an admin turned "
        "cluster changes on; every change is in the activity log",
    )


async def policies(session: AsyncSession) -> Evidence:
    scans = await _latest_scans(session)
    rows = []
    for scan in scans:
        for rule in (scan.summary or {}).get("rules") or []:
            rows.append(
                {
                    "cluster": scan.cluster_id,
                    "policy": f"{rule.get('kind')}/{rule.get('name')}",
                    "action": rule.get("action"),
                    "violations": rule.get("violations", 0),
                    "audited_at": rule.get("audited_at"),
                }
            )
    return Evidence(
        source="policies",
        title="Admission policies",
        found=bool(rows),
        summary=(
            f"{len(rows)} policies recorded at the newest scans"
            if rows
            else "No admission policies were recorded at the newest scans"
        ),
        facts={"policies": len(rows), "refusing": sum(1 for r in rows if r["action"] == "deny")},
        rows=rows[:MAX_ROWS],
        how="Cluster Security, Policies. This table holds what the newest scan recorded "
        "(Gatekeeper). Kyverno and Kubernetes policies, and exceptions with their end dates, "
        "are read live on that page",
    )


async def incidents(session: AsyncSession, since: datetime, until: datetime) -> Evidence:
    query = (
        select(Investigation)
        .where(
            Investigation.org_id == DEFAULT_ORG,
            Investigation.created_at >= since,
            Investigation.created_at < until,
            Investigation.healthy.is_(False),
        )
        .order_by(Investigation.created_at.desc())
        .limit(MAX_ROWS)
    )
    found = list((await session.execute(query)).scalars())
    rows = [
        {
            "detected_at": i.created_at,
            "investigated_by": i.finished_at,
            "cluster": i.cluster_id,
            "namespace": i.namespace,
            "severity": i.severity,
            "root_cause": redact(i.summary or "")[:300],
            "investigation": i.id,
        }
        for i in found
    ]
    fixes = (
        await session.execute(
            select(AutofixRun.status, func.count())
            .where(
                AutofixRun.org_id == DEFAULT_ORG,
                AutofixRun.created_at >= since,
                AutofixRun.created_at < until,
            )
            .group_by(AutofixRun.status)
        )
    ).all()
    return Evidence(
        source="incidents",
        title="Incidents detected and investigated",
        found=bool(rows),
        summary=f"{len(rows)} investigations found a problem in the period",
        facts={"investigations": len(rows), "automatic_fixes": {s: c for s, c in fixes}},
        rows=rows,
        how="Cluster Doctor, History. Each row links to an investigation with its timeline, "
        "evidence and root cause: the facts an early warning or incident report needs",
    )


async def supply_chain(session: AsyncSession) -> Evidence:
    states = (
        await session.execute(
            select(SupplyCheck.state, func.count())
            .where(SupplyCheck.org_id == DEFAULT_ORG)
            .group_by(SupplyCheck.state)
        )
    ).all()
    counts = {state: count for state, count in states}
    signers = (
        await session.execute(select(func.count()).where(SupplySigner.org_id == DEFAULT_ORG))
    ).scalar_one()
    documents = (
        await session.execute(
            select(func.count(func.distinct(VexStatement.document))).where(
                VexStatement.org_id == DEFAULT_ORG
            )
        )
    ).scalar_one()
    checked = sum(counts.values())
    rows = [{"signature": state, "images": count} for state, count in sorted(counts.items())]
    return Evidence(
        source="supply-chain",
        title="Image signatures, SBOMs and VEX",
        found=checked > 0 or signers > 0 or documents > 0,
        summary=(
            f"{counts.get('verified', 0)} of {checked} running images carry a signature from a "
            "trusted signer"
            if checked
            else "Image signatures have not been verified yet"
        ),
        facts={
            "trusted_signers": signers,
            "images_checked": checked,
            "vex_documents": documents,
            "sbom": "produced per image on request, CycloneDX or SPDX",
        },
        rows=rows,
        how="Cluster Security, Supply chain: the last signature check of each cluster (Cosign), "
        "the VEX documents an admin uploaded, and an SBOM download per image",
    )


async def everything(
    session: AsyncSession, since: datetime, until: datetime
) -> dict[Source, Evidence]:
    blocks = [
        await vulnerabilities(session),
        await hardening(session),
        await secrets(session),
        await activity(session, since, until),
        await access(session),
        await policies(session),
        await incidents(session, since, until),
        await supply_chain(session),
    ]
    return {block.source: block for block in blocks}
