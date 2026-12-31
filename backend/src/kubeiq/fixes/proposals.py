"""Change proposals (ADR 0054): an AI tool drafts a fix over MCP, a person decides in the app.

A proposal is a typed change from the closed list Apply Fix already has (``detectors/changes``),
about the workload of one diagnosed incident, with a reason. It is planned on the live object
when it arrives, so nonsense never reaches a reviewer, and it changes nothing. Turning it into a
change is Apply Fix itself: a signed-in person reviews the dry run and applies it through the
gate of ADR 0009. No token can do that.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.agent.diagnosis import Diagnosis
from kubeiq.auth import repository as audit
from kubeiq.auth.deps import Principal
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.kube import InvalidPathError
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.db.models import DEFAULT_ORG, ChangeProposal, Fix, Investigation
from kubeiq.detectors.changes import Change, TargetKind
from kubeiq.fixes import live, plan, service
from kubeiq.fixes.models import FixOut, Review
from kubeiq.security.text import clean

PROPOSE = "fix.propose"
APPROVE = "fix.proposal.approve"
REJECT = "fix.proposal.reject"
OPEN_FOR = timedelta(days=7)
KEEP = timedelta(days=180)
MAX_OPEN = 10  # per person: a reviewer's list must stay readable
MAX_REASON = 600
MAX_LISTED = 100

Status = Literal["open", "applied", "rejected", "expired"]
_CHANGE: TypeAdapter[Change] = TypeAdapter(Change)
_NAME = r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$"


class ProposalError(Exception):
    """Why a proposal was not taken, in words for the AI tool."""


class Proposed(BaseModel):
    """What an AI tool may ask for: one field of one object, with the value it holds now.

    Flat on purpose, so that the schema a model sees is small. Which fields are needed depends on
    ``type``; ``to_change`` builds the typed change and refuses anything else. A variable
    (``env``) is not here: its value would have to pass through the tool and be shown to the
    reviewer, and it may be a credential.
    """

    model_config = ConfigDict(extra="forbid")

    type: Literal[
        "image", "probe_port", "resource", "selector", "scale_target", "ingress_backend"
    ] = Field(description="What kind of field to change")
    kind: TargetKind = Field(description="Kind of the object to change")
    name: str = Field(max_length=253, pattern=_NAME, description="Name of the object")
    was: str | int | None = Field(
        default=None, description="What the field holds now. Leave out when it is not set"
    )
    value: str | int = Field(description="What the field should hold")
    container: str | None = Field(
        default=None, max_length=63, pattern=_NAME, description="image, probe_port, resource"
    )
    init: bool = Field(default=False, description="The container is an init container")
    probe: Literal["readiness", "liveness"] | None = Field(default=None, description="probe_port")
    handler: Literal["httpGet", "tcpSocket"] | None = Field(default=None, description="probe_port")
    section: Literal["requests", "limits"] | None = Field(default=None, description="resource")
    resource: Literal["cpu", "memory"] | None = Field(default=None, description="resource")
    key: str | None = Field(default=None, max_length=317, description="selector: the label key")
    pointer: str | None = Field(
        default=None,
        max_length=128,
        description="ingress_backend: where the Service name is, such as "
        "/spec/rules/0/http/paths/0/backend/service/name",
    )

    def to_change(self, namespace: str) -> Change:
        target = {"kind": self.kind, "namespace": namespace, "name": self.name}
        fields: dict[str, Any] = {"type": self.type, "target": target, "was": self.was}
        if self.type == "image":
            fields |= {"container": self.container, "init": self.init, "image": self.value}
        elif self.type == "probe_port":
            fields |= {
                "container": self.container,
                "probe": self.probe,
                "handler": self.handler,
                "port": self.value,
            }
        elif self.type == "resource":
            fields |= {
                "container": self.container,
                "init": self.init,
                "section": self.section,
                "resource": self.resource,
                "value": str(self.value),
            }
        elif self.type == "selector":
            fields |= {"key": self.key, "value": self.value}
        elif self.type == "ingress_backend":
            fields |= {"pointer": self.pointer, "value": self.value}
        else:
            fields |= {"value": self.value}
        try:
            # Strict: "8080" is not a port, and 512 is not a quantity.
            return _CHANGE.validate_python(
                {k: v for k, v in fields.items() if v is not None}, strict=True
            )
        except ValidationError as exc:
            missing = sorted({str(e["loc"][-1]) for e in exc.errors()})
            raise ProposalError(
                f"A change of type {self.type} needs valid values for: {', '.join(missing)}"
            ) from None


class ProposalOut(BaseModel):
    id: str
    investigation_id: str
    incident_id: str
    cluster_id: str
    namespace: str
    target: str
    summary: str
    reason: str
    username: str
    via: str
    status: Status
    fix_id: str | None
    decided_by: str | None
    decided_at: datetime | None
    created_at: datetime
    expires_at: datetime
    can_decide: bool = False  # the reader may apply or reject it


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def status_of(row: ChangeProposal, now: datetime | None = None) -> Status:
    if row.status == "open" and _aware(row.expires_at) <= (now or datetime.now(UTC)):
        return "expired"
    return row.status  # type: ignore[return-value]


def to_out(row: ChangeProposal, user: Principal | None = None) -> ProposalOut:
    state = status_of(row)
    return ProposalOut(
        id=row.id,
        investigation_id=row.investigation_id,
        incident_id=row.incident_id,
        cluster_id=row.cluster_id,
        namespace=row.namespace,
        target=row.target,
        summary=row.summary,
        reason=row.reason,
        username=row.username,
        via=row.via,
        status=state,
        fix_id=row.fix_id if state == "applied" else None,
        decided_by=row.decided_by,
        decided_at=_aware(row.decided_at) if row.decided_at else None,
        created_at=_aware(row.created_at),
        expires_at=_aware(row.expires_at),
        can_decide=bool(
            user and state == "open" and user.access.can("fix", row.cluster_id, row.namespace)
        ),
    )


def _concerns(diagnosis: Diagnosis, change: Change) -> bool:
    """Whether the change is on an object the diagnosis is about. A proposal cannot reach for a
    healthy workload next to the broken one."""
    target = change.target
    want = (target.kind.lower(), target.namespace, target.name)
    for ref in (diagnosis.workload, *diagnosis.affected, *diagnosis.related):
        parts = ref.split("/")
        if len(parts) == 3 and (parts[0].lower(), parts[1], parts[2]) == want:
            return True
    return False


async def propose(
    session: AsyncSession,
    registry: ClusterRegistry,
    user: Principal,
    investigation: Investigation,
    diagnosis: Diagnosis,
    proposed: Proposed,
    namespace: str,
    reason: str,
) -> ChangeProposal:
    """Check the proposal against the live object and keep it for a person. Changes nothing in
    the cluster. The caller checked that the user may investigate the namespace."""
    change = proposed.to_change(namespace)
    if investigation.namespace and investigation.namespace != namespace:
        raise ProposalError("This object is outside the investigated namespace")
    if not _concerns(diagnosis, change):
        raise ProposalError(
            "A proposal must be about the incident's workload or an object it names as affected"
        )
    try:
        path = plan.path_of(change.target)
        api = await asyncio.to_thread(registry.api_client, investigation.cluster_id)
        now = await asyncio.to_thread(live.get, api, path)
        planned = plan.plan(change, now, None)
    except (InvalidPathError, KeyError):
        raise ProposalError("This object cannot be changed by a proposal") from None
    except plan.PlanError as exc:
        raise ProposalError(str(exc)) from None
    except Exception as exc:
        raise ProposalError(f"KubeiQ could not read the object: {describe_error(exc)}") from None

    stored = change.model_dump(mode="json")
    mine = (
        await session.scalars(
            select(ChangeProposal).where(
                ChangeProposal.org_id == DEFAULT_ORG,
                ChangeProposal.user_id == user.user_id,
                ChangeProposal.status == "open",
                ChangeProposal.expires_at > datetime.now(UTC),
            )
        )
    ).all()
    for row in mine:
        same_incident = (row.investigation_id, row.incident_id) == (
            investigation.id,
            diagnosis.incident_id,
        )
        if same_incident and row.change == stored:
            return row  # agents repeat themselves
    if len(mine) >= MAX_OPEN:
        raise ProposalError(
            f"You have {MAX_OPEN} proposals waiting for a decision. Ask the user to review them"
        )
    row = ChangeProposal(
        investigation_id=investigation.id,
        incident_id=diagnosis.incident_id,
        cluster_id=investigation.cluster_id,
        namespace=namespace,
        target=plan.audit_target(change.target),
        change=stored,
        summary=planned.summary,
        reason=clean(reason, MAX_REASON),
        user_id=user.user_id,
        username=user.username,
        via=(user.token.name if user.token else "the app")[:128],
        expires_at=datetime.now(UTC) + OPEN_FOR,
    )
    session.add(row)
    # The table grows only here. What was decided is in Activity.
    await session.execute(
        delete(ChangeProposal).where(
            ChangeProposal.org_id == DEFAULT_ORG,
            ChangeProposal.created_at < datetime.now(UTC) - KEEP,
        )
    )
    await session.commit()
    await audit.record(
        session,
        user.username,
        PROPOSE,
        target=row.target,
        cluster_id=row.cluster_id,
        namespace=row.namespace,
        detail=f"Proposed through {row.via}: {row.summary}. Nothing changed",
    )
    return row


async def listed(
    session: AsyncSession,
    user: Principal,
    *,
    status: Status | None = None,
    investigation_id: str | None = None,
    incident_id: str | None = None,
    mine: bool = False,
) -> list[ChangeProposal]:
    """Newest first, only those in namespaces the user may investigate."""
    query = select(ChangeProposal).where(ChangeProposal.org_id == DEFAULT_ORG)
    if investigation_id:
        query = query.where(ChangeProposal.investigation_id == investigation_id)
    if incident_id:
        query = query.where(ChangeProposal.incident_id == incident_id)
    if mine:
        query = query.where(ChangeProposal.user_id == user.user_id)
    if status in ("applied", "rejected"):
        query = query.where(ChangeProposal.status == status)
    elif status:
        query = query.where(ChangeProposal.status == "open")
    rows = await session.scalars(query.order_by(ChangeProposal.created_at.desc()).limit(500))
    return [
        row
        for row in rows.all()
        if user.access.can("investigate", row.cluster_id, row.namespace)
        and (status is None or status_of(row) == status)
    ][:MAX_LISTED]


async def count_open(session: AsyncSession, user: Principal) -> int:
    if user.access.admin:
        query = select(func.count()).select_from(ChangeProposal)
        query = query.where(
            ChangeProposal.org_id == DEFAULT_ORG,
            ChangeProposal.status == "open",
            ChangeProposal.expires_at > datetime.now(UTC),
        )
        return int(await session.scalar(query) or 0)
    return len(await listed(session, user, status="open"))


async def get(session: AsyncSession, user: Principal, proposal_id: str) -> ChangeProposal:
    """Someone who may not see it gets the answer a made-up id gets."""
    row = await session.get(ChangeProposal, proposal_id)
    if (
        row is None
        or row.org_id != DEFAULT_ORG
        or not user.access.can("investigate", row.cluster_id, row.namespace)
    ):
        raise HTTPException(status_code=404, detail="Proposal not found")
    return row


def _open(row: ChangeProposal) -> None:
    state = status_of(row)
    if state != "open":
        raise HTTPException(status_code=409, detail=f"This proposal is {state}")


async def review(
    caller: service.Caller,
    row: ChangeProposal,
    investigation: Investigation,
    diagnosis: Diagnosis,
) -> Review:
    """The proposal as an Apply Fix review: the same dry run, gate and record (ADR 0023)."""
    _open(row)
    try:
        change = _CHANGE.validate_python(row.change)
    except ValidationError:
        raise HTTPException(status_code=409, detail="This proposal can no longer be read") from None
    found = await service.review(
        caller, investigation, diagnosis.model_copy(update={"change": change}), None
    )
    # Each reviewer has a review of their own: a second one must not take the first one's away.
    await caller.session.execute(update(Fix).where(Fix.id == found.id).values(proposal_id=row.id))
    await caller.session.commit()
    return found


async def apply(caller: service.Caller, row: ChangeProposal, confirm: str | None) -> Fix:
    """Apply the review this person made of the proposal, then close the proposal."""
    _open(row)
    fix = await caller.session.scalar(
        select(Fix)
        .where(
            Fix.org_id == DEFAULT_ORG,
            Fix.proposal_id == row.id,
            Fix.user_id == caller.user.user_id,
            Fix.status == "review",
        )
        .order_by(Fix.created_at.desc())
        .limit(1)
    )
    if fix is None:
        raise HTTPException(status_code=409, detail="Review the proposal first")
    fix = await service.apply(caller, fix, confirm)
    await caller.session.execute(
        update(ChangeProposal)
        .where(ChangeProposal.id == row.id, ChangeProposal.status == "open")
        .values(
            status="applied",
            fix_id=fix.id,
            decided_by=caller.user.username,
            decided_at=datetime.now(UTC),
        )
    )
    await caller.session.commit()
    await caller.session.refresh(row)
    await caller.note(
        fix, APPROVE, f"Applied the proposal of {row.username} ({row.via}): {row.summary}", True
    )
    return fix


async def reject(session: AsyncSession, user: Principal, row: ChangeProposal) -> ChangeProposal:
    """Whoever may apply fixes there, or the person whose tool proposed it."""
    _open(row)
    if not (user.access.can("fix", row.cluster_id, row.namespace) or user.user_id == row.user_id):
        raise HTTPException(
            status_code=403, detail="Your projects do not allow you to decide on fixes here"
        )
    done = await session.execute(
        update(ChangeProposal)
        .where(ChangeProposal.id == row.id, ChangeProposal.status == "open")
        .values(status="rejected", decided_by=user.username, decided_at=datetime.now(UTC))
    )
    await session.commit()
    await session.refresh(row)
    if int(getattr(done, "rowcount", 0) or 0) == 1:
        await audit.record(
            session,
            user.username,
            REJECT,
            target=row.target,
            cluster_id=row.cluster_id,
            namespace=row.namespace,
            detail=f"Rejected the proposal of {row.username} ({row.via}): {row.summary}",
        )
    return row


def fix_out(fix: Fix) -> FixOut:
    return service.to_out(fix)
