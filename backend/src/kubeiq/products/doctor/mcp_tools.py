"""Cluster Doctor's MCP tools: start an investigation and read its result."""

import asyncio
from typing import Any

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import select

from kubeiq.agent.diagnosis import Diagnosis
from kubeiq.auth.deps import LoginThrottle, Principal, check
from kubeiq.clusters.registry import get_registry
from kubeiq.db.models import DEFAULT_ORG, Investigation, InvestigationStatus
from kubeiq.db.session import get_sessionmaker
from kubeiq.fixes import proposals
from kubeiq.investigations import reading
from kubeiq.investigations.models import InvestigationDetail, InvestigationRequest
from kubeiq.investigations.runner import get_broker, get_runner
from kubeiq.mcp.tools import Args, Cluster, Id, Namespace, Tool, ToolError, Workload, see, sentence
from kubeiq.products.doctor.investigations import start_investigation

MAX_DIAGNOSES = 20
WAIT_SECONDS = 45.0  # under the 60 seconds many clients allow a tool call
starts = LoginThrottle(limit=20, window=600)  # investigations one user may start over MCP
drafts = LoginThrottle(limit=10, window=600)  # proposals one user's tools may send


class InvestigateArgs(Args):
    cluster: Cluster
    namespace: Namespace | None = Field(
        default=None, description="Leave out for the whole cluster, if you may read all of it"
    )
    workload: Workload | None = None


class InvestigationArgs(Args):
    investigation_id: Id
    workload: Workload | None = None


class ProposeArgs(Args):
    investigation_id: Id
    incident_id: str = Field(min_length=1, max_length=512, description="From that investigation")
    namespace: Namespace = Field(description="Namespace of the object to change")
    change: proposals.Proposed
    reason: str = Field(
        min_length=10,
        max_length=proposals.MAX_REASON,
        description="Why this change fixes the incident, for the person who decides",
    )


class ProposalsArgs(Args):
    status: proposals.Status | None = None


async def propose_change(user: Principal, args: ProposeArgs) -> Any:
    """Keep a typed change for a person to review. Nothing reaches the cluster from here."""
    async with get_sessionmaker()() as session:
        investigation = await reading.readable(session, user, args.investigation_id)
        check(user, "investigate", investigation.cluster_id, args.namespace)
        diagnosis = reading.find_diagnosis(investigation, args.incident_id)
        if not drafts.allow(user.user_id):
            raise ToolError("Too many proposals. Wait a few minutes")
        try:
            row = await proposals.propose(
                session,
                get_registry(),
                user,
                investigation,
                diagnosis,
                args.change,
                args.namespace,
                args.reason,
            )
        except proposals.ProposalError as exc:
            raise ToolError(str(exc)) from None
    return _proposal(row) | {
        "next": "Nothing has changed. Tell the user to review this proposal in KubeiQ: Cluster "
        "Doctor, the investigation, the incident. Only a signed-in person can apply it"
    }


def _proposal(row: Any) -> dict[str, Any]:
    out = proposals.to_out(row)
    return out.model_dump(
        mode="json",
        include={"id", "status", "summary", "target", "namespace", "decided_by", "expires_at"},
        exclude_none=True,
    ) | {"cluster": out.cluster_id, "investigation_id": out.investigation_id}


async def list_proposals(user: Principal, args: ProposalsArgs) -> Any:
    async with get_sessionmaker()() as session:
        rows = await proposals.listed(session, user, status=args.status, mine=True)
    return [_proposal(row) for row in rows[:30]]


async def investigate(user: Principal, args: InvestigateArgs) -> Any:
    see(user, args.cluster)
    names = user.access.namespaces(args.cluster, "investigate")
    if args.namespace is None and names:
        some = ", ".join(sorted(names))
        raise HTTPException(403, f"You may read only some namespaces here. Pick one of: {some}")
    check(user, "investigate", args.cluster, args.namespace)
    async with get_sessionmaker()() as session:
        # Agents repeat themselves: a scan of the same scope that is still running is reused.
        running = await session.scalar(
            select(Investigation.id)
            .where(
                Investigation.org_id == DEFAULT_ORG,
                Investigation.cluster_id == args.cluster,
                Investigation.namespace.is_(None)
                if args.namespace is None
                else Investigation.namespace == args.namespace,
                Investigation.status.in_([InvestigationStatus.QUEUED, InvestigationStatus.RUNNING]),
            )
            .order_by(Investigation.created_at.desc())
            .limit(1)
        )
        if running is None:
            if not starts.allow(user.user_id):
                raise ToolError("Too many investigations started. Wait a few minutes")
            started = await start_investigation(
                InvestigationRequest(cluster_id=args.cluster, namespace=args.namespace),
                session,
                get_registry(),
                get_runner(),
                user,
            )
            running = started.id
    return await _result(user, running, args.workload)


async def get_investigation(user: Principal, args: InvestigationArgs) -> Any:
    return await _result(user, args.investigation_id, args.workload)


async def _result(user: Principal, investigation_id: str, workload: str | None) -> Any:
    # Subscribe before reading the status, so the end cannot slip in between.
    async with get_broker().subscribe(investigation_id) as queue:
        detail = await _detail(user, investigation_id)
        if not InvestigationStatus(detail.status).finished:
            try:
                async with asyncio.timeout(WAIT_SECONDS):
                    while await queue.get() is not None:
                        pass
            except TimeoutError:
                pass
            detail = await _detail(user, investigation_id)
    result: dict[str, Any] = {
        "investigation_id": detail.id,
        "cluster": detail.cluster_id,
        "namespace": detail.namespace or "all",
        "status": detail.status,
    }
    if not InvestigationStatus(detail.status).finished:
        result["next"] = "Still running. Call get_investigation with this investigation_id"
        return result
    if detail.report is None:
        return result | {"error": detail.error or "The investigation failed"}
    found = [d for d in detail.report.diagnoses if workload is None or _about(d, workload)]
    result["healthy"] = not found
    if workload:
        result["workload"] = workload
        if not found:
            result["note"] = "No problem found on this workload. Check its name if you expected one"
    result["checked"] = detail.report.checked
    if detail.report.gaps:
        result["could_not_check"] = [g.model_dump(mode="json") for g in detail.report.gaps]
    result["incidents"] = [
        {
            "incident_id": d.incident_id,
            "workload": d.workload,
            "severity": d.severity,
            "title": d.title,
            "root_cause": d.root_cause,
            "confidence": d.confidence,
            "fix": d.fix_steps[:1],
        }
        | sentence(detail.memory.get(d.incident_id))
        for d in found[:MAX_DIAGNOSES]
    ]
    if len(found) > MAX_DIAGNOSES:
        result["more_incidents"] = len(found) - MAX_DIAGNOSES
    if found:
        result["next"] = "Call get_diagnosis for the evidence and the fix commands of one incident"
    return result


def _about(diagnosis: Diagnosis, workload: str) -> bool:
    """Whether a diagnosis concerns the workload, itself or among the affected objects."""
    want = workload.split("/")
    for ref in (diagnosis.workload, *diagnosis.affected):
        have = ref.split("/")
        same_name = have[-1].lower() == want[-1].lower()
        same_kind = len(want) == 1 or have[0].lower() == want[0].lower()
        same_namespace = len(want) < 3 or (len(have) == 3 and have[1] == want[1])
        if same_name and same_kind and same_namespace:
            return True
    return False


async def _detail(user: Principal, investigation_id: str) -> InvestigationDetail:
    async with get_sessionmaker()() as session:
        return await reading.detail(session, user, investigation_id)


TOOLS = [
    Tool(
        "investigate",
        "Investigate a namespace or workload",
        "Find what is broken in a cluster, a namespace or one workload, and why: root cause and "
        "first fix step per incident. Starts a KubeiQ scan (it reads the cluster and changes "
        "nothing there) and waits up to 45 seconds; if it is still running, call "
        "get_investigation.",
        InvestigateArgs,
        investigate,
        reads_only=False,  # it adds a scan to KubeiQ's history and may use its AI model
    ),
    Tool(
        "get_investigation",
        "Get an investigation",
        "The result of an investigation, waiting up to 45 seconds if it is still running.",
        InvestigationArgs,
        get_investigation,
    ),
    Tool(
        "propose_change",
        "Propose a change for a person to approve",
        "Draft a fix for an incident of an investigation. KubeiQ checks it against the live "
        "object and keeps it; it changes nothing. A signed-in person reviews the exact change in "
        "KubeiQ and applies or rejects it. Only one field of the incident's own workload: an "
        "image tag, a probe port, a CPU or memory request or limit, a Service selector value, an "
        "autoscaler's target or an Ingress backend. Give the value the field holds now as `was`.",
        ProposeArgs,
        propose_change,
        reads_only=False,  # it adds a proposal to KubeiQ; the cluster is only read
        records_itself=True,
    ),
    Tool(
        "list_proposals",
        "List your proposals",
        "The changes proposed with your access and what was decided: open, applied, rejected "
        "or expired.",
        ProposalsArgs,
        list_proposals,
    ),
]
