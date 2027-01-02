"""Accepting a finding or a vulnerability for a while (ADR 0057): who, when, why and until when.

Nothing is hidden. An accepted result stays in the scan and in every list, marked; it is only
left out of the open counts, the top of the list and the messages. When its date passes it is open
again by itself, because the date is looked at each time results are read.

What an acceptance is about must survive the next scan and must not grow into something else:

- a finding: the object and the checks that reported it. A later finding on that object is covered
  while one of those checks still reports it and it is not more severe than it was. Or, when asked
  for, the same checks on every object of one namespace.
- a vulnerability: the CVE and the image without its tag, in one namespace or wherever it runs. A
  new tag that still has the CVE stays accepted until the date; a CVE that is rated worse later
  comes back.
"""

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.core.times import UtcDatetime
from kubeiq.db.models import DEFAULT_ORG, SecurityAcceptance
from kubeiq.products.security.merge import image_repository
from kubeiq.products.security.models import (
    SEVERITIES,
    Accepted,
    Finding,
    Severity,
    Target,
    Vulnerability,
)

MAX_DAYS = 365
MAX_ACTIVE = 2000  # per cluster
KEEP = timedelta(days=400)  # after it ended
LISTED = 500


class TooManyError(RuntimeError):
    pass


class AcceptIn(BaseModel):
    cluster_id: str = Field(min_length=1, max_length=512)
    kind: Literal["finding", "vulnerability"]
    reason: str = Field(min_length=3, max_length=500)
    expires_at: UtcDatetime
    # A finding of the latest scan, by its key. ``whole_namespace``: the same checks on every
    # object of its namespace, which only an admin may decide.
    key: str | None = Field(default=None, max_length=2000)
    whole_namespace: bool = False
    # A vulnerability: the CVE and the image, in one namespace or (None) wherever it runs.
    vulnerability: str | None = Field(default=None, max_length=100)
    image: str | None = Field(default=None, max_length=500)
    namespace: str | None = Field(default=None, max_length=253)


class AcceptanceOut(BaseModel):
    id: str
    kind: Literal["finding", "vulnerability"]
    scope: Literal["object", "namespace", "image"]
    namespace: str | None
    target: Target | None
    checks: list[str]
    vulnerability: str | None
    image: str | None
    severity: Severity
    title: str
    reason: str
    by: str
    at: UtcDatetime
    until: UtcDatetime
    state: Literal["active", "expired", "ended"]
    ended_at: UtcDatetime | None
    ended_by: str | None
    covers: int = 0  # results of the latest scan it covers, among those the reader may see


def _scope(row: SecurityAcceptance) -> Literal["object", "namespace", "image"]:
    if row.kind == "vulnerability":
        return "image"
    return "object" if row.target_name else "namespace"


def state(row: SecurityAcceptance, now: datetime) -> Literal["active", "expired", "ended"]:
    if row.ended_at is not None:
        return "ended"
    return "active" if row.expires_at > now else "expired"


def out(row: SecurityAcceptance, now: datetime, covers: int = 0) -> AcceptanceOut:
    target = (
        Target(kind=row.target_kind, name=row.target_name, namespace=row.namespace)
        if row.target_kind and row.target_name
        else None
    )
    return AcceptanceOut(
        id=row.id,
        kind=row.kind,
        scope=_scope(row),
        namespace=row.namespace,
        target=target,
        checks=list(row.checks or []),
        vulnerability=row.vulnerability,
        image=row.image,
        severity=row.severity,
        title=row.title,
        reason=row.reason,
        by=row.created_by,
        at=row.created_at,
        until=row.expires_at,
        state=state(row, now),
        ended_at=row.ended_at,
        ended_by=row.ended_by,
        covers=covers,
    )


def _mark(row: SecurityAcceptance) -> Accepted:
    return Accepted(
        id=row.id,
        reason=row.reason,
        by=row.created_by,
        at=row.created_at,
        until=row.expires_at,
        scope=_scope(row),
    )


def _not_worse(severity: str, row: SecurityAcceptance) -> bool:
    known = row.severity if row.severity in SEVERITIES else "low"
    return SEVERITIES.index(severity) >= SEVERITIES.index(known)


def covers_finding(row: SecurityAcceptance, finding: Finding) -> bool:
    if row.kind != "finding" or not _not_worse(finding.severity, row):
        return False
    target = finding.target
    if row.target_name:
        same = (row.target_kind, row.target_name, row.namespace) == (
            target.kind,
            target.name,
            target.namespace,
        )
    else:
        same = row.namespace is not None and row.namespace == target.namespace
    return same and bool({f"{c.tool}:{c.id}" for c in finding.checks} & set(row.checks or []))


def covers_vulnerability(row: SecurityAcceptance, v: Vulnerability) -> bool:
    if row.kind != "vulnerability" or row.vulnerability != v.id or not _not_worse(v.severity, row):
        return False
    if row.image != image_repository(v.image):
        return False
    # Wherever it runs, or in every namespace the reader sees it run in.
    return row.namespace is None or (
        bool(v.workloads) and all(w.namespace == row.namespace for w in v.workloads)
    )


def mark(
    rows: Sequence[SecurityAcceptance],
    findings: Iterable[Finding] = (),
    vulnerabilities: Iterable[Vulnerability] = (),
) -> dict[str, int]:
    """Set ``accepted`` on what the active acceptances cover. Returns how many each one covers."""
    counts: dict[str, int] = {}
    for_findings = [r for r in rows if r.kind == "finding"]
    for f in findings:
        f.accepted = None
        for row in for_findings:
            if covers_finding(row, f):
                f.accepted = _mark(row)
                counts[row.id] = counts.get(row.id, 0) + 1
                break
    by_cve: dict[str, list[SecurityAcceptance]] = {}
    for row in rows:
        if row.kind == "vulnerability" and row.vulnerability:
            by_cve.setdefault(row.vulnerability, []).append(row)
    for v in vulnerabilities:
        v.accepted = None
        candidates = by_cve.get(v.id)
        if not candidates:
            continue
        whole = next((r for r in candidates if covers_vulnerability(r, v)), None)
        if whole is None and v.workloads:
            # Several acceptances, one for each namespace it runs in, cover it together.
            repository = image_repository(v.image)
            parts = {
                r.namespace: r
                for r in candidates
                if r.namespace and r.image == repository and _not_worse(v.severity, r)
            }
            if all(w.namespace in parts for w in v.workloads):
                whole = min(parts.values(), key=lambda r: r.expires_at)
        if whole is not None:
            v.accepted = _mark(whole)
            counts[whole.id] = counts.get(whole.id, 0) + 1
    return counts


async def active(
    session: AsyncSession, cluster_id: str, now: datetime | None = None
) -> list[SecurityAcceptance]:
    now = now or datetime.now(UTC)
    rows = await session.scalars(
        select(SecurityAcceptance)
        .where(
            SecurityAcceptance.org_id == DEFAULT_ORG,
            SecurityAcceptance.cluster_id == cluster_id,
            SecurityAcceptance.ended_at.is_(None),
            SecurityAcceptance.expires_at > now,
        )
        .order_by(SecurityAcceptance.created_at)
    )
    return list(rows.all())


async def listed(session: AsyncSession, cluster_id: str) -> list[SecurityAcceptance]:
    """Active ones and those that ended, newest first."""
    rows = await session.scalars(
        select(SecurityAcceptance)
        .where(
            SecurityAcceptance.org_id == DEFAULT_ORG, SecurityAcceptance.cluster_id == cluster_id
        )
        .order_by(SecurityAcceptance.created_at.desc())
        .limit(LISTED)
    )
    return list(rows.all())


def expiry(value: datetime, now: datetime) -> datetime:
    """An acceptance always ends: within a year, and not in the past."""
    if value <= now:
        raise ValueError("Choose a date in the future")
    if value > now + timedelta(days=MAX_DAYS, hours=1):
        raise ValueError(f"The longest is {MAX_DAYS} days. Accept it again then, if it still holds")
    return value


async def add(session: AsyncSession, row: SecurityAcceptance, now: datetime) -> SecurityAcceptance:
    """Save it. An older active one about exactly the same thing ends, so there is one answer."""
    await session.execute(
        delete(SecurityAcceptance).where(
            SecurityAcceptance.org_id == DEFAULT_ORG,
            func.coalesce(SecurityAcceptance.ended_at, SecurityAcceptance.expires_at) < now - KEEP,
        )
    )
    current = await active(session, row.cluster_id, now)
    if len(current) >= MAX_ACTIVE:
        raise TooManyError(
            f"This cluster has {MAX_ACTIVE} accepted results. End some of them first"
        )
    for old in current:
        if (
            old.kind,
            old.namespace,
            old.target_kind,
            old.target_name,
            old.vulnerability,
            old.image,
        ) == (
            row.kind,
            row.namespace,
            row.target_kind,
            row.target_name,
            row.vulnerability,
            row.image,
        ) and (row.kind == "vulnerability" or set(old.checks or []) == set(row.checks or [])):
            old.ended_at, old.ended_by = now, row.created_by
    session.add(row)
    await session.commit()
    return row


async def end(session: AsyncSession, row: SecurityAcceptance, username: str) -> None:
    if row.ended_at is None:
        row.ended_at, row.ended_by = datetime.now(UTC), username
        await session.commit()


async def one(
    session: AsyncSession, acceptance_id: str, cluster_id: str
) -> SecurityAcceptance | None:
    """An acceptance of this cluster, by its id."""
    row: SecurityAcceptance | None = await session.scalar(
        select(SecurityAcceptance).where(
            SecurityAcceptance.org_id == DEFAULT_ORG,
            SecurityAcceptance.cluster_id == cluster_id,
            SecurityAcceptance.id == acceptance_id,
        )
    )
    return row


async def forget_clusters(session: AsyncSession, cluster_ids: set[str]) -> None:
    await session.execute(
        delete(SecurityAcceptance).where(
            SecurityAcceptance.org_id == DEFAULT_ORG,
            SecurityAcceptance.cluster_id.in_(cluster_ids),
        )
    )
