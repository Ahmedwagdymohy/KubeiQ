"""Cluster Security API (/api/v1/security), within the user's access.

Viewing results follows the user's namespaces: cluster-scoped findings (cluster roles, the
control plane) and framework scores need access to the whole cluster, like starting a scan.
"""

import asyncio
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.agent.connection import Task
from kubeiq.agent.llm import AnsweredBy, LLMError
from kubeiq.agent.routing import get_llm
from kubeiq.auth import repository
from kubeiq.auth.deps import AdminUser, CurrentUser, LoginThrottle, Principal, check
from kubeiq.clusters.base import ClusterNotFoundError
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.registry import ClusterRegistry, get_registry
from kubeiq.core.bodies import read_limited
from kubeiq.core.config import get_settings
from kubeiq.db.models import SecurityAcceptance, SecurityScan
from kubeiq.db.session import get_session
from kubeiq.intake import service as intake
from kubeiq.investigations.models import UtcDatetime
from kubeiq.network.models import NetworkCoverage, WorkloadCoverage
from kubeiq.network.service import coverage as network_coverage
from kubeiq.products.security import (
    acceptances,
    admission_api,
    ai,
    aiposture,
    digest,
    exposure,
    groups,
    inuse,
    manifests,
    merge,
    nodes,
    runtime,
    schedule,
    service,
    supply,
    supply_api,
    tools,
    uploads,
)
from kubeiq.products.security.models import (
    SEVERITIES,
    Comparison,
    FailedImage,
    Finding,
    FixedItem,
    NodeChecks,
    PolicyRule,
    Target,
    Vulnerability,
)

router = APIRouter(prefix="/security", tags=["security"])

Session = Annotated[AsyncSession, Depends(get_session)]
Registry = Annotated[ClusterRegistry, Depends(get_registry)]
ClusterId = Annotated[str, Query(min_length=1)]
MAX_ROWS = 5000


class ScanOut(BaseModel):
    id: str
    status: str
    step: str | None
    started_by: str
    started_at: UtcDatetime
    finished_at: UtcDatetime | None
    score: int | None
    error: str | None
    trigger: Literal["manual", "schedule"] = "manual"


class ToolOut(BaseModel):
    name: str
    version: str
    installed: bool
    custom: bool  # an admin pointed KubeiQ at their own binary
    # The first characters of the checksum the download must have. None for an admin's binary,
    # which KubeiQ cannot vouch for, and where this platform has no build.
    checksum: str | None = None


class StatusOut(BaseModel):
    latest: ScanOut | None
    last_completed: ScanOut | None
    tools: list[ToolOut]
    can_scan: bool  # needs to investigate the whole cluster
    schedule: schedule.ScheduleOut
    last_scheduled: ScanOut | None


class Point(BaseModel):
    at: UtcDatetime
    score: int | None
    # With access to the whole cluster only.
    critical: int | None = None
    high: int | None = None


class ChangesOut(BaseModel):
    """What changed since the scan before, in the namespaces the user may read."""

    state: Literal["first", "compared", "none"]
    since: UtcDatetime | None
    notes: list[str]
    findings: int  # new ones
    vulnerabilities: int
    critical: int  # of both
    top: list[Finding]
    fixed: list[FixedItem]
    fixed_total: int


class OverviewOut(BaseModel):
    scan: ScanOut
    cluster_wide: bool
    findings: dict[str, int]  # open ones: what was accepted is counted in ``accepted``
    vulnerabilities: dict[str, int]
    accepted: dict[str, int]  # findings and vulnerabilities someone accepted, still listed
    fixable: int
    images: int
    images_failed: list[FailedImage]  # with access to the whole cluster only
    frameworks: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    refused: dict[str, int]
    top: list[Finding]
    history: list[Point]
    ai_summary: ai.PostureSummary | None
    changes: ChangesOut | None  # None: scanned before KubeiQ compared scans


class ScheduleSave(schedule.ScheduleIn):
    cluster_id: str = Field(min_length=1, max_length=512)


class ScanIn(BaseModel):
    cluster_id: str = Field(min_length=1)


class FixIn(BaseModel):
    cluster_id: str = Field(min_length=1)
    key: str = Field(min_length=1, max_length=2000)


class ManifestIn(BaseModel):
    yaml: str = Field(min_length=1, max_length=uploads.MAX_FILE)


def _scope(user: Principal, cluster_id: str) -> set[str] | None:
    """The namespaces the user may read in the cluster (None: all of it); 403 when none."""
    clusters = user.access.clusters()
    if not user.is_admin and clusters is not None and cluster_id not in clusters:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your projects do not include this cluster")
    return user.access.namespaces(cluster_id)


def _out(scan: SecurityScan | None) -> ScanOut | None:
    return _one(scan) if scan is not None else None


def _one(scan: SecurityScan) -> ScanOut:
    return ScanOut.model_validate(scan, from_attributes=True)


async def _completed(session: AsyncSession, cluster_id: str) -> SecurityScan:
    scan = await service.latest_completed(session, cluster_id)
    if scan is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This cluster has not been scanned yet")
    return scan


@router.get("/status", response_model=StatusOut)
async def get_status(session: Session, user: CurrentUser, cluster_id: ClusterId) -> StatusOut:
    _scope(user, cluster_id)
    tool_rows = []
    for name in tools.TOOLS:
        try:
            path = tools.resolve(name)
        except tools.ToolError:
            path = None
        tool_rows.append(
            ToolOut(
                name=name,
                version=tools.REGISTRY[name].version,
                installed=path is not None,
                custom=bool(tools.override(name)),
                checksum=tools.pinned(name),
            )
        )
    return StatusOut(
        latest=_out(await service.latest(session, cluster_id)),
        last_completed=_out(await service.latest_completed(session, cluster_id)),
        tools=tool_rows,
        can_scan=user.access.can("investigate", cluster_id, None),
        schedule=await schedule.load(session, cluster_id),
        last_scheduled=_out(await service.latest_scheduled(session, cluster_id)),
    )


@router.put("/schedule", response_model=schedule.ScheduleOut)
async def save_schedule(
    body: ScheduleSave, session: Session, registry: Registry, user: AdminUser
) -> schedule.ScheduleOut:
    """Scans the cluster by itself from now on, so it is for admins."""
    known = {c.id for c in registry.list_clusters()} & await repository.project_clusters(session)
    if body.cluster_id not in known:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Choose a cluster that is in a project")
    plan = schedule.ScheduleIn.model_validate(body.model_dump(exclude={"cluster_id"}))
    result = await schedule.save(session, body.cluster_id, plan, user.username)
    await repository.record(
        session,
        user.username,
        "security.schedule",
        cluster_id=body.cluster_id,
        detail=plan.said(),
    )
    return result


@router.post("/scans", response_model=ScanOut, status_code=status.HTTP_202_ACCEPTED)
async def start_scan(
    body: ScanIn, session: Session, registry: Registry, user: CurrentUser
) -> ScanOut:
    """Scanning reads the whole cluster, so it needs to be allowed in all of it."""
    check(user, "investigate", body.cluster_id, None)
    try:
        registry.get_cluster(body.cluster_id)
    except ClusterNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    try:
        scan = await service.start(session, registry, body.cluster_id, user.username)
    except service.ScanBusyError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await repository.record(
        session,
        user.username,
        "security.scan",
        cluster_id=body.cluster_id,
        detail="Started a security scan",
    )
    return _one(scan)


@router.get("/overview", response_model=OverviewOut)
async def get_overview(session: Session, user: CurrentUser, cluster_id: ClusterId) -> OverviewOut:
    namespaces = _scope(user, cluster_id)
    scan = await _completed(session, cluster_id)
    summary = scan.summary or {}
    rows = await service.items(session, scan.id, "finding", namespaces)
    cluster_wide = namespaces is None
    findings = summary.get("findings") or {}
    vulnerabilities = summary.get("vulnerabilities") or {}
    fixable = int(summary.get("fixable") or 0) if cluster_wide else 0
    accepting = await acceptances.active(session, cluster_id)
    accepted = {"findings": 0, "vulnerabilities": 0}
    if accepting:
        # The counts of the scan are of everything; what is accepted is counted apart.
        found = [Finding.model_validate(r) for r in rows]
        acceptances.mark(accepting, found)
        accepted["findings"] = sum(1 for f in found if f.accepted)
        findings = _by_severity(f.severity for f in found if f.accepted is None)
        rows = [r for r, f in zip(rows, found, strict=True) if f.accepted is None]
    elif namespaces is not None:
        findings = await service.count_for(session, scan.id, namespaces)
    if namespaces is not None or any(a.kind == "vulnerability" for a in accepting):
        vulns = service.whole_vulnerabilities(
            await service.items(session, scan.id, "vulnerability", namespaces)
        )
        acceptances.mark(accepting, vulnerabilities=vulns)
        accepted["vulnerabilities"] = sum(1 for v in vulns if v.accepted)
        still = [v for v in vulns if v.accepted is None]
        vulnerabilities = _by_severity(v.severity for v in still)
        fixable = sum(1 for v in still if v.fixed) if cluster_wide else 0
    ran = summary.get("tools") or []
    if not cluster_wide:
        ran = [t for t in ran if t.get("tool") != "kube-bench"]  # it is about the nodes
    return OverviewOut(
        scan=_one(scan),
        cluster_wide=cluster_wide,
        findings=findings,
        vulnerabilities=vulnerabilities,
        accepted=accepted,
        fixable=fixable,
        images=int(summary.get("images") or 0),
        images_failed=summary.get("images_failed") or [] if cluster_wide else [],
        frameworks=summary.get("frameworks") or [] if cluster_wide else [],
        tools=ran,
        refused=summary.get("refused") or {},
        top=[Finding.model_validate(r) for r in rows[:8]],
        history=[
            _point(s, cluster_wide) for s in reversed(await service.history(session, cluster_id))
        ],
        ai_summary=ai.PostureSummary.model_validate(scan.ai_summary)
        if cluster_wide and scan.ai_summary
        else None,
        changes=await _changes(session, scan, rows, namespaces),
    )


def _by_severity(found: Iterable[str]) -> dict[str, int]:
    counts = Counter(found)
    return {s: counts.get(s, 0) for s in SEVERITIES}


def _point(scan: SecurityScan, cluster_wide: bool) -> Point:
    found = (scan.summary or {}).get("findings") or {}
    if not cluster_wide:
        return Point(at=scan.started_at, score=scan.score)
    return Point(
        at=scan.started_at,
        score=scan.score,
        critical=found.get("critical"),
        high=found.get("high"),
    )


async def _changes(
    session: AsyncSession,
    scan: SecurityScan,
    findings: list[dict[str, Any]],
    namespaces: set[str] | None,
) -> ChangesOut | None:
    raw = (scan.summary or {}).get("comparison")
    if not raw:
        return None
    comparison = Comparison.model_validate(raw)
    new = [Finding.model_validate(f) for f in findings if f.get("new")]
    # One image's vulnerability is stored for each namespace that runs it.
    vulnerable = {
        (v["image"], v["id"], v["package"]): v["severity"]
        for v in await service.items(session, scan.id, "vulnerability", namespaces)
        if v.get("new")
    }
    fixed = await service.items(session, scan.id, "fixed", namespaces)
    fixed.sort(key=lambda f: SEVERITIES.index(f["severity"]))
    return ChangesOut(
        state=comparison.state,
        since=comparison.since,
        # What is said about the nodes is for who may see them.
        notes=[n for n in comparison.notes if namespaces is None or "kube-bench" not in n],
        findings=len(new),
        vulnerabilities=len(vulnerable),
        critical=sum(1 for f in new if f.severity == "critical")
        + sum(1 for severity in vulnerable.values() if severity == "critical"),
        top=new[:5],
        fixed=[FixedItem.model_validate(f) for f in fixed[:50]],
        fixed_total=len(fixed),
    )


@router.get("/findings", response_model=list[Finding])
async def get_findings(session: Session, user: CurrentUser, cluster_id: ClusterId) -> list[Finding]:
    namespaces = _scope(user, cluster_id)
    scan = await _completed(session, cluster_id)
    rows = await service.items(session, scan.id, "finding", namespaces)
    found = [Finding.model_validate(r) for r in rows[:MAX_ROWS]]
    acceptances.mark(await acceptances.active(session, cluster_id), found)
    return found


@router.get("/vulnerabilities", response_model=list[Vulnerability])
async def get_vulnerabilities(
    session: Session, user: CurrentUser, cluster_id: ClusterId
) -> list[Vulnerability]:
    namespaces = _scope(user, cluster_id)
    scan = await _completed(session, cluster_id)
    found = service.whole_vulnerabilities(
        await service.items(session, scan.id, "vulnerability", namespaces)
    )[:MAX_ROWS]
    acceptances.mark(await acceptances.active(session, cluster_id), vulnerabilities=found)
    return supply.apply_vex(found, await supply.statements(session))


class InUseOut(BaseModel):
    """Runtime-aware ranking: what the last scan knew, and how to get it when it knew nothing."""

    usage: inuse.RuntimeUse | None  # None: scanned before KubeiQ looked, or never
    command: str  # installs Kubescape's node agent; KubeiQ never runs it


@router.get("/in-use", response_model=InUseOut)
async def get_in_use(
    session: Session, registry: Registry, user: CurrentUser, cluster_id: ClusterId
) -> InUseOut:
    """How many of the vulnerabilities the reader may see are loaded at runtime."""
    namespaces = _scope(user, cluster_id)
    scan = await service.latest_completed(session, cluster_id)
    raw = (scan.summary or {}).get("in_use") if scan else None
    usage = inuse.RuntimeUse.model_validate(raw) if raw else None
    if usage is not None and scan is not None and namespaces is not None:
        # Someone with some namespaces gets the numbers of those, not the cluster's.
        seen = service.whole_vulnerabilities(
            await service.items(session, scan.id, "vulnerability", namespaces)
        )
        marks = [v.loaded for v in seen]
        usage = inuse.RuntimeUse(
            state=usage.state,
            note=usage.note,
            loaded=sum(1 for m in marks if m),
            not_loaded=sum(1 for m in marks if m is False),
            unknown=sum(1 for m in marks if m is None),
        )
    try:
        name = registry.get_cluster(cluster_id).name
    except ClusterNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    return InUseOut(usage=usage, command=inuse.install_command(name))


@router.get("/controls")
async def get_controls(
    session: Session, user: CurrentUser, cluster_id: ClusterId
) -> list[dict[str, Any]]:
    """Framework controls describe the whole cluster: access to all of it is needed."""
    check(user, "read", cluster_id, None)
    scan = await _completed(session, cluster_id)
    return await service.items(session, scan.id, "control", None)


class NetworkOut(BaseModel):
    """Coverage as of the last scan. ``summary`` is None for scans made before it existed."""

    summary: NetworkCoverage | None
    workloads: list[WorkloadCoverage]


@router.get("/network", response_model=NetworkOut)
async def get_network(session: Session, user: CurrentUser, cluster_id: ClusterId) -> NetworkOut:
    namespaces = _scope(user, cluster_id)
    scan = await _completed(session, cluster_id)
    raw = (scan.summary or {}).get("network")
    summary = NetworkCoverage.model_validate(raw) if raw else None
    if summary is not None and namespaces is not None:
        summary.policies = 0  # counted over the whole cluster
    rows = await service.items(session, scan.id, "coverage", namespaces)
    return NetworkOut(
        summary=summary, workloads=[WorkloadCoverage.model_validate(r) for r in rows[:MAX_ROWS]]
    )


@router.get("/policies", response_model=list[PolicyRule])
async def get_policies(
    session: Session, user: CurrentUser, cluster_id: ClusterId
) -> list[PolicyRule]:
    """Gatekeeper's constraints and their counts span the cluster, like framework controls. The
    violations themselves are findings and follow the reader's namespaces."""
    check(user, "read", cluster_id, None)
    scan = await _completed(session, cluster_id)
    return [PolicyRule.model_validate(r) for r in (scan.summary or {}).get("rules") or []]


class NodesOut(BaseModel):
    """``scan``: what the last scan read (None before the first). ``now``: what is installed at
    this moment, or why that cannot be seen."""

    scan: NodeChecks | None
    now: nodes.NodeStatus | None
    problem: str | None = None
    namespace: str


@router.get("/nodes", response_model=NodesOut)
async def get_nodes(
    session: Session, registry: Registry, user: CurrentUser, cluster_id: ClusterId
) -> NodesOut:
    """Nodes belong to no namespace: access to the whole cluster is needed."""
    check(user, "read", cluster_id, None)
    scan = await service.latest_completed(session, cluster_id)
    raw = (scan.summary or {}).get("nodes") if scan else None
    out = NodesOut(
        scan=NodeChecks.model_validate(raw) if raw else None,
        now=None,
        namespace=get_settings().node_checks_namespace,
    )
    try:
        api = registry.api_client(cluster_id)
        out.now = await asyncio.to_thread(nodes.status, api)
    except ClusterNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except Exception as exc:
        out.problem = describe_error(exc)
    return out


class InstallOut(BaseModel):
    command: str
    complete: bool  # an image was given, so it can be pasted as it is


@router.get("/nodes/install", response_model=InstallOut)
async def get_install(
    registry: Registry,
    user: CurrentUser,
    cluster_id: ClusterId,
    image: Annotated[str | None, Query(max_length=350)] = None,
) -> InstallOut:
    """The command that installs kube-bench, for this cluster. KubeiQ never runs it."""
    check(user, "read", cluster_id, None)
    if image and not nodes.valid_image(image):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Give the image with its digest: name@sha256: and 64 hexadecimal characters",
        )
    try:
        api = registry.api_client(cluster_id)
        command = await asyncio.to_thread(nodes.install_command, api, image or None)
    except ClusterNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, describe_error(exc)) from exc
    return InstallOut(command=command, complete=bool(image))


@router.get("/runtime", response_model=runtime.RuntimeOut)
async def get_runtime(
    session: Session,
    user: CurrentUser,
    cluster_id: ClusterId,
    hours: Annotated[int, Query(ge=1, le=336)] = 168,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> runtime.RuntimeOut:
    """What Falco reported about the namespaces the user may investigate, like every alert: they
    quote command lines (ADR 0036). Alerts about a node need the whole cluster."""
    namespaces = _scope(user, cluster_id)
    where = user.access.namespaces(cluster_id, "investigate")
    if where is not None and not where:
        check(user, "investigate", cluster_id, None)  # nowhere here: refused
    since = datetime.now(UTC) - timedelta(hours=hours)
    rows = await intake.recent(
        session, clusters={cluster_id}, since=since, runtime=True, limit=2000
    )
    scan = await service.latest_completed(session, cluster_id)
    covered = await service.items(session, scan.id, "coverage", namespaces) if scan else []
    workloads = [Target(kind=w["kind"], name=w["name"], namespace=w["namespace"]) for w in covered]
    sources = await intake.list_sources(session)
    return runtime.RuntimeOut(
        connected=bool(rows)
        or any(
            s.kind == "falco" and any(c.cluster_id == cluster_id for c in intake.scopes_of(s))
            for s in sources
        ),
        alerts=[
            runtime.view(alert, source, workloads)
            for alert, source in rows
            if user.access.can("investigate", cluster_id, alert.namespace)
        ][:limit],
    )


async def _llm(session: AsyncSession, task: Task) -> AnsweredBy:
    llm = await get_llm(session, get_settings(), task)
    if llm is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Connect an AI model in Settings first")
    return AnsweredBy(llm)


@router.post("/summary", response_model=ai.PostureSummary)
async def summarize(body: ScanIn, session: Session, user: CurrentUser) -> ai.PostureSummary:
    """A plain summary of the latest scan, written once and kept with it."""
    check(user, "investigate", body.cluster_id, None)
    scan = await _completed(session, body.cluster_id)
    if scan.ai_summary:
        return ai.PostureSummary.model_validate(scan.ai_summary)
    llm = await _llm(session, Task.SECURITY_SUMMARY)
    findings = [
        Finding.model_validate(r) for r in await service.items(session, scan.id, "finding", None)
    ]
    vulns = [
        Vulnerability.model_validate(r)
        for r in await service.items(session, scan.id, "vulnerability", None)
    ]
    # The summary is about what is open. What was accepted is not for the model to argue with.
    acceptances.mark(await acceptances.active(session, body.cluster_id), findings, vulns)
    supply.apply_vex(vulns, await supply.statements(session))
    findings = [f for f in findings if f.accepted is None][:20]
    vulns = [v for v in vulns if v.to_do][:15]
    try:
        result = await ai.summarize(
            llm, ai.summary_input(scan.score, scan.summary or {}, findings, vulns)
        )
    except LLMError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "The AI reply was not usable. Try again"
        ) from exc
    result.model, result.fell_back = llm.model, llm.fell_back
    scan.ai_summary = result.model_dump()
    await session.commit()
    return result


@router.post("/fix", response_model=ai.FindingFix)
async def fix_finding(
    body: FixIn, session: Session, registry: Registry, user: CurrentUser
) -> ai.FindingFix:
    namespaces = _scope(user, body.cluster_id)
    scan = await _completed(session, body.cluster_id)
    rows = await service.items(session, scan.id, "finding", namespaces)
    found = next((Finding.model_validate(r) for r in rows if r.get("key") == body.key), None)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That finding is not in the latest scan")
    check(user, "investigate", body.cluster_id, found.target.namespace)
    llm = await _llm(session, Task.SECURITY_FIX)
    try:
        api = registry.api_client(body.cluster_id)
        result = await ai.fix(llm, api, found)
        result.model, result.fell_back = llm.model, llm.fell_back
        return result
    except ClusterNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except LLMError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, str(exc) or "The AI reply was not usable"
        ) from exc
    except Exception as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, describe_error(exc)) from exc


# --- Fixes that close many results, and the weekly message about them --------------------------


@router.get("/fixes", response_model=list[groups.FixGroup])
async def get_fixes(
    session: Session, user: CurrentUser, cluster_id: ClusterId
) -> list[groups.FixGroup]:
    """The fixes that close the most, first. From what the reader may see, without what was
    accepted."""
    namespaces = _scope(user, cluster_id)
    scan = await _completed(session, cluster_id)
    findings = [
        Finding.model_validate(r)
        for r in (await service.items(session, scan.id, "finding", namespaces))[:MAX_ROWS]
    ]
    vulns = service.whole_vulnerabilities(
        await service.items(session, scan.id, "vulnerability", namespaces)
    )
    acceptances.mark(await acceptances.active(session, cluster_id), findings, vulns)
    supply.apply_vex(vulns, await supply.statements(session))
    return await asyncio.to_thread(groups.build, findings, vulns)


@router.get("/digest", response_model=digest.DigestOut)
async def get_digest(session: Session, user: AdminUser) -> digest.DigestOut:
    return await digest.load(session)


@router.put("/digest", response_model=digest.DigestOut)
async def save_digest(body: digest.DigestIn, session: Session, user: AdminUser) -> digest.DigestOut:
    """It sends messages by itself from now on, so it is for admins."""
    result = await digest.save(session, body, user.username)
    await repository.record(session, user.username, "security.digest", detail=body.said())
    return result


# --- Accepting a result for a while (ADR 0057) --------------------------------------------------


def _may_read(user: Principal, cluster_id: str, namespace: str | None) -> bool:
    return user.access.can("read", cluster_id, namespace)


@router.get("/acceptances", response_model=list[acceptances.AcceptanceOut])
async def get_acceptances(
    session: Session, user: CurrentUser, cluster_id: ClusterId
) -> list[acceptances.AcceptanceOut]:
    """Who accepted what, why and until when: the active ones and those that ended."""
    namespaces = _scope(user, cluster_id)
    now = datetime.now(UTC)
    rows = [
        r
        for r in await acceptances.listed(session, cluster_id)
        if _may_read(user, cluster_id, r.namespace)
    ]
    counts: dict[str, int] = {}
    scan = await service.latest_completed(session, cluster_id)
    current = [r for r in rows if acceptances.state(r, now) == "active"]
    if scan is not None and current:
        findings = [
            Finding.model_validate(r)
            for r in await service.items(session, scan.id, "finding", namespaces)
        ]
        vulns = service.whole_vulnerabilities(
            await service.items(session, scan.id, "vulnerability", namespaces)
        )
        counts = acceptances.mark(current, findings, vulns)
    rows.sort(key=lambda r: acceptances.state(r, now) != "active")
    return [acceptances.out(r, now, counts.get(r.id, 0)) for r in rows]


@router.post(
    "/acceptances", response_model=acceptances.AcceptanceOut, status_code=status.HTTP_201_CREATED
)
async def accept(
    body: acceptances.AcceptIn, session: Session, user: CurrentUser
) -> acceptances.AcceptanceOut:
    """Accept a finding or a vulnerability until a date. It is a decision about the object, so it
    needs the right to edit there (the whole cluster for what belongs to no namespace). For every
    object of a namespace at once, present and future, it needs an admin."""
    namespaces = _scope(user, body.cluster_id)
    now = datetime.now(UTC)
    scan = await _completed(session, body.cluster_id)
    row = SecurityAcceptance(
        cluster_id=body.cluster_id,
        kind=body.kind,
        reason=body.reason.strip(),
        created_by=user.username,
        created_at=now,
    )
    if body.kind == "finding":
        if not body.key:  # never the first finding that happens to have no key
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Name the finding")
        if body.whole_namespace and not user.is_admin:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, "Only admins can accept for a whole namespace"
            )
        rows = await service.items(session, scan.id, "finding", namespaces)
        found = next((Finding.model_validate(r) for r in rows if r.get("key") == body.key), None)
        if found is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "That finding is not in the latest scan")
        if body.whole_namespace and found.target.namespace is None:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "This object belongs to no namespace"
            )
        row.namespace = found.target.namespace
        if not body.whole_namespace:
            row.target_kind, row.target_name = found.target.kind, found.target.name
        row.checks = sorted({f"{c.tool}:{c.id}" for c in found.checks})
        row.severity, row.title = found.severity, found.title[:300]
        what = f"{found.title}"[:200]
    else:
        if not body.vulnerability or not body.image:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "Name the vulnerability and its image"
            )
        vulns = service.whole_vulnerabilities(
            await service.items(session, scan.id, "vulnerability", namespaces)
        )
        known = next(
            (
                v
                for v in vulns
                if v.id == body.vulnerability
                and v.image == body.image
                and (
                    body.namespace is None
                    or any(w.namespace == body.namespace for w in v.workloads)
                )
            ),
            None,
        )
        if known is None:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, "That vulnerability is not in the latest scan"
            )
        row.namespace = body.namespace
        row.vulnerability, row.image = known.id, merge.image_repository(known.image)[:500]
        row.severity, row.title = known.severity, (known.title or known.id)[:300]
        what = f"{known.id} in {row.image}"
    check(user, "edit", body.cluster_id, row.namespace)
    try:
        row.expires_at = acceptances.expiry(body.expires_at, now)
        await acceptances.add(session, row, now)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except acceptances.TooManyError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await repository.record(
        session,
        user.username,
        "security.accept",
        target=what,
        cluster_id=body.cluster_id,
        namespace=row.namespace,
        detail=f"Until {row.expires_at.date().isoformat()}: {row.reason}"[:500],
    )
    return acceptances.out(row, now)


@router.delete("/acceptances/{acceptance_id}", status_code=status.HTTP_204_NO_CONTENT)
async def end_acceptance(
    acceptance_id: str, session: Session, user: CurrentUser, cluster_id: ClusterId
) -> None:
    """End one early: what it covered is open again. The row stays, with who ended it."""
    _scope(user, cluster_id)
    row = await acceptances.one(session, acceptance_id, cluster_id)
    if row is None or not _may_read(user, cluster_id, row.namespace):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That acceptance does not exist")
    check(user, "edit", cluster_id, row.namespace)
    if row.ended_at is None:
        await acceptances.end(session, row, user.username)
        await repository.record(
            session,
            user.username,
            "security.accept.end",
            target=(row.vulnerability and f"{row.vulnerability} in {row.image}") or row.title[:200],
            cluster_id=cluster_id,
            namespace=row.namespace,
        )


# --- Manifests, before they are in a cluster ----------------------------------------------------

_manifest_calls = LoginThrottle(limit=30, window=300)
UPLOAD_SECONDS = 60


async def _check_manifest(name: str, data: bytes) -> manifests.ManifestReport:
    try:
        return await manifests.scan(name, data)
    except uploads.UploadError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except manifests.BusyError as exc:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, str(exc)) from exc
    except (tools.ToolError, OSError) as exc:
        detail = str(exc) if isinstance(exc, tools.ToolError) else "The check could not run"
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail) from exc


def _count_manifest(user: Principal) -> None:
    if not _manifest_calls.allow(user.username):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "That was many checks in a row. Wait a few minutes"
        )


@router.post("/manifests/check", response_model=manifests.ManifestReport)
async def check_manifest(body: ManifestIn, user: CurrentUser) -> manifests.ManifestReport:
    """Check pasted YAML. It touches no cluster, so every signed-in user may; nothing is stored."""
    _count_manifest(user)
    return await _check_manifest("pasted.yaml", body.yaml.encode())


@router.post("/manifests/upload", response_model=manifests.ManifestReport)
async def upload_manifest(
    request: Request, user: CurrentUser, name: Annotated[str, Query(min_length=1, max_length=255)]
) -> manifests.ManifestReport:
    """Check an uploaded file or archive. The body is the file itself."""
    _count_manifest(user)
    try:
        data = await read_limited(request, uploads.MAX_UPLOAD, UPLOAD_SECONDS)
    except TimeoutError as exc:
        raise HTTPException(status.HTTP_408_REQUEST_TIMEOUT, "The upload took too long") from exc
    if data is None:
        most = uploads.MAX_UPLOAD // 1024 // 1024
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, f"The most is {most} MB")
    return await _check_manifest(name, data)


class AiPostureOut(aiposture.AiPosture):
    problem: str | None = None  # the cluster could not be read


@router.get("/ai", response_model=AiPostureOut)
async def get_ai_posture(
    registry: Registry, user: CurrentUser, cluster_id: ClusterId
) -> AiPostureOut:
    """AI workloads and what each could reach, read now, within the reader's namespaces."""
    namespaces = _scope(user, cluster_id)
    try:
        api = registry.api_client(cluster_id)
        found = await asyncio.to_thread(
            aiposture.read, api, network_coverage, exposure.exposed_workloads
        )
    except ClusterNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except Exception as exc:
        return AiPostureOut(problem=describe_error(exc))
    return AiPostureOut(**aiposture.scoped(found, namespaces).model_dump())


router.include_router(supply_api.router)
router.include_router(admission_api.router)
