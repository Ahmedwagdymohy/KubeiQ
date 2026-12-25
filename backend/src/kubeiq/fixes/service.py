"""Review, apply and undo a fix (ADR 0023).

The browser never says what to change. It names an incident; the server takes the typed change
the rules stored with the diagnosis, plans it on the live object, has the API server try it (dry
run) and keeps the exact edits. Applying names that review and nothing else.
"""

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, NoReturn

from fastapi import HTTPException
from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from pydantic import BaseModel
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.agent.diagnosis import Diagnosis
from kubeiq.auth import repository as audit
from kubeiq.auth.changes import allow_change, production_name
from kubeiq.auth.deps import Principal
from kubeiq.clusters.base import ClusterNotFoundError
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.kube import InvalidPathError
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.core import products
from kubeiq.db.models import DEFAULT_ORG, AuditEvent, Fix, Investigation
from kubeiq.detectors.changes import WORKLOADS, Target
from kubeiq.fixes import live, plan
from kubeiq.fixes.live import RefusalError
from kubeiq.fixes.models import FixOut, Review
from kubeiq.settings.crypto import SecretError, decrypt, encrypt

APPLY = "k8s.fix"
UNDO = "k8s.fix.undo"
REVIEW_FOR = timedelta(minutes=10)
UNDO_FOR = timedelta(hours=24)
UNDO_TRIES = 3


class FixData(BaseModel):
    """What was reviewed, word for word. Stored encrypted."""

    target: Target
    problem: str | None
    workload: str
    path: str
    uid: str
    version: str  # resourceVersion at the review
    edits: list[plan.Edit]
    ops: list[dict[str, Any]]
    expected: dict[str, Any]  # the object as the dry run returned it
    typed: str | None = None
    written_at: str | None = None  # by the cluster's clock


def load(fix: Fix) -> FixData | None:
    if fix.data is None:
        return None
    try:
        return FixData.model_validate(json.loads(decrypt(fix.data)))
    except (SecretError, ValueError):
        return None  # the encryption key changed: it can no longer be applied or undone


def store(data: FixData) -> str:
    return encrypt(data.model_dump_json())


def to_out(fix: Fix, now: datetime | None = None) -> FixOut:
    out = FixOut.model_validate(fix)
    out.can_undo = _undoable(fix, now or datetime.now(UTC))
    return out


def _undoable(fix: Fix, now: datetime) -> bool:
    return (
        fix.status == "applied"
        and fix.data is not None
        and fix.applied_at is not None
        and now - fix.applied_at < UNDO_FOR
    )


@dataclass
class Caller:
    """Who asks, where, and the record every outcome leaves."""

    session: AsyncSession
    registry: ClusterRegistry
    user: Principal

    async def note(self, fix: Fix, action: str, detail: str, ok: bool) -> None:
        await audit.record(
            self.session,
            self.user.username,
            action,
            target=fix.target,
            cluster_id=fix.cluster_id,
            namespace=fix.namespace,
            detail=detail,
            ok=ok,
        )

    async def refuse(self, fix: Fix, action: str, status: int, why: str) -> NoReturn:
        await self.note(fix, action, f"Refused: {why}", ok=False)
        raise HTTPException(status_code=status, detail=why)

    async def allow(self, fix: Fix, action: str, confirm: str | None, ask_name: bool) -> None:
        await allow_change(
            self.session,
            self.registry,
            self.user,
            fix.cluster_id,
            fix.namespace,
            confirm,
            action,
            fix.target,
            permission="fix",
            ask_name=ask_name,
        )

    async def api(self, fix: Fix, action: str) -> ApiClient:
        try:
            return self.registry.api_client(fix.cluster_id)
        except ClusterNotFoundError as exc:
            await self.refuse(fix, action, 404, str(exc))
        except Exception as exc:
            await self.refuse(fix, action, 502, describe_error(exc))


async def _cluster[T](fn: Callable[..., T], *args: Any, secret: str | None = None, **kw: Any) -> T:
    """Call the cluster. A clear "no" becomes a RefusalError; anything else is left as it is,
    because after a timeout or a 5xx nobody knows whether a change went through."""
    try:
        return await asyncio.to_thread(fn, *args, **kw)
    except ApiException as exc:
        if exc.status and 400 <= exc.status < 500 and exc.status not in (408, 429):
            raise live.refusal(exc, secret) from None
        raise


async def review(
    caller: Caller, investigation: Investigation, diagnosis: Diagnosis, value: str | None
) -> Review:
    """Plan the fix on the live object and have the API server try it. Changes nothing."""
    session, change = caller.session, diagnosis.change
    if change is None:
        raise HTTPException(
            status_code=422, detail="KubeiQ cannot make this fix itself. Use the command instead"
        )
    target = change.target
    fix = Fix(
        investigation_id=investigation.id,
        incident_id=diagnosis.incident_id,
        cluster_id=investigation.cluster_id,
        namespace=target.namespace,
        target=plan.audit_target(target),
        summary="",
        user_id=caller.user.user_id,
        username=caller.user.username,
        status="review",
    )
    await caller.allow(fix, APPLY, None, ask_name=False)
    # Where the scan could see. A stored fix never points outside it.
    if investigation.namespace and investigation.namespace != target.namespace:
        await caller.refuse(fix, APPLY, 422, "This fix is outside the investigated namespace")
    typed = value if plan.ask(change) is not None else None
    secret = typed if change.type == "env" else None
    api = await caller.api(fix, APPLY)
    try:
        path = plan.path_of(target)
        now = await _cluster(live.get, api, path)
        planned = plan.plan(change, now, value)
        ops, wanted = plan.patch(now, planned.edits)
        result = await _cluster(live.send, api, path, ops, dry_run=True, secret=secret)
    except InvalidPathError:
        raise HTTPException(status_code=422, detail="This fix has no valid target") from None
    except plan.PlanError as exc:
        raise HTTPException(status_code=409 if exc.stale else 422, detail=str(exc)) from None
    except RefusalError as exc:
        await caller.note(fix, APPLY, f"Refused in review: {exc}", ok=False)
        raise HTTPException(status_code=exc.status, detail=exc.shown) from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=describe_error(exc)) from None
    if not plan.holds(result, planned.edits, "after"):
        await caller.refuse(
            fix, APPLY, 422, "The cluster would not keep this change: a policy in it sets the field"
        )

    # The API server may write the same amount another way (1000m as 1): keep its spelling.
    edits = [e.model_copy(update={"after": plan.read(result, e.at)}) for e in planned.edits]
    for edit in edits:
        plan.write(wanted, edit)
    warnings = _warnings(target, now)
    if live.tidy(wanted) != live.tidy(result):
        warnings.append(
            "The cluster adds changes of its own to this one (an admission webhook). "
            "The review shows them too"
        )
    await _forget_old(session)
    fix.summary = planned.summary
    fix.created_at = datetime.now(UTC)
    fix.data = store(
        FixData(
            target=target,
            problem=diagnosis.problem,
            workload=diagnosis.workload,
            path=path,
            uid=now["metadata"]["uid"],
            version=now["metadata"]["resourceVersion"],
            edits=edits,
            ops=ops,
            expected=live.tidy(result),
            typed=secret,
        )
    )
    session.add(fix)
    await session.commit()
    return Review(
        id=fix.id,
        summary=fix.summary,
        target=fix.target,
        namespace=fix.namespace,
        before=live.show(now, edits, secret is not None),
        after=live.show(result, edits, secret is not None),
        owners=live.managed_by(now),
        warnings=warnings,
        confirm_name=await production_name(session, caller.registry, fix.cluster_id),
        expires_at=fix.created_at + REVIEW_FOR,
    )


def _warnings(target: Target, obj: dict[str, Any]) -> list[str]:
    spec = obj.get("spec") or {}
    strategy = (spec.get("updateStrategy") or {}).get("type")
    if spec.get("paused"):
        return ["This Deployment is paused: its pods are not replaced until it is resumed"]
    if strategy == "OnDelete":
        return ["Its pods are only replaced when someone deletes them (update strategy OnDelete)"]
    if target.kind in WORKLOADS:
        return ["Its pods are replaced with new ones"]
    return []


async def _forget_old(session: AsyncSession) -> None:
    """Reviews nobody applied, and the edits of fixes that can no longer be undone."""
    now = datetime.now(UTC)
    await session.execute(
        delete(Fix).where(Fix.status == "review", Fix.created_at < now - REVIEW_FOR)
    )
    await session.execute(
        update(Fix)
        .where(Fix.data.is_not(None), Fix.applied_at < now - UNDO_FOR)
        .where(Fix.status != "review")
        .values(data=None)
    )
    await session.commit()


async def _claim(session: AsyncSession, fix: Fix, old: str, new: str) -> bool:
    """Move a fix to its next state if nobody else did first. Decided by the database, so two
    clicks, two people or two KubeiQ processes cannot both go on."""
    claimed = await session.execute(
        update(Fix).where(Fix.id == fix.id, Fix.status == old).values(status=new)
    )
    await session.commit()
    if int(getattr(claimed, "rowcount", 0) or 0) != 1:
        return False
    await session.refresh(fix)
    return True


async def apply(caller: Caller, fix: Fix, confirm: str | None) -> Fix:
    """Send the reviewed patch. The API server refuses it if the object changed since."""
    session = caller.session
    if fix.user_id != caller.user.user_id:
        await caller.refuse(fix, APPLY, 403, "This is someone else's review. Open your own")
    await caller.allow(fix, APPLY, confirm, ask_name=True)
    if fix.status != "review":
        await caller.refuse(fix, APPLY, 409, "This review was already used. Review the fix again")
    if datetime.now(UTC) - fix.created_at > REVIEW_FOR:
        await caller.refuse(fix, APPLY, 409, "This review is too old. Review the fix again")
    data = load(fix)
    if data is None:
        await caller.refuse(fix, APPLY, 409, "This review can no longer be used. Review it again")
    api = await caller.api(fix, APPLY)
    if not await _claim(session, fix, "review", "applying"):
        await caller.refuse(fix, APPLY, 409, "This review was already used. Review the fix again")

    note: str | None = None
    try:
        result = await _cluster(live.send, api, data.path, data.ops, secret=data.typed)
    except RefusalError as exc:
        await _failed(caller, fix, str(exc))
        raise HTTPException(status_code=exc.status, detail=exc.shown) from None
    except Exception as exc:
        why = describe_error(exc)
        found = await _look(api, data)
        if found is None:
            fix.status, fix.detail = "unknown", f"{why}. The change may have been made"
            fix.applied_at = datetime.now(UTC)
            await session.commit()
            await caller.note(fix, APPLY, f"{fix.summary}. Unknown result: {why}", ok=False)
            raise HTTPException(status_code=502, detail=fix.detail) from None
        if not _was_applied(found, data):
            why = f"{why}. The object is unchanged"
            await _failed(caller, fix, why)
            raise HTTPException(status_code=502, detail=why) from None
        result, note = found, "The cluster did not answer in time, but the change was made"

    data.written_at = live.written_at(result)
    if note is None and live.tidy(result) != data.expected:
        where = "Cluster Manager" if products.is_on("manager") else "the cluster"
        note = (
            "The cluster stored something other than the review showed (an admission webhook). "
            f"Look at the object in {where}"
        )
    fix.status, fix.verdict, fix.detail = "applied", "checking", note
    fix.applied_at = datetime.now(UTC)
    fix.data = store(data)
    await session.commit()
    await caller.note(fix, APPLY, f"{fix.summary}{f'. {note}' if note else ''}", ok=True)
    return fix


async def _failed(caller: Caller, fix: Fix, why: str) -> None:
    fix.status, fix.detail, fix.data = "failed", why, None
    await caller.session.commit()
    await caller.note(fix, APPLY, f"{fix.summary}. Failed: {why}", ok=False)


async def _look(api: ApiClient, data: FixData) -> dict[str, Any] | None:
    """The object now, or None when the cluster still does not answer."""
    try:
        return await asyncio.to_thread(live.get, api, data.path)
    except ApiException as exc:
        return {} if exc.status == 404 else None
    except Exception:
        return None


def _was_applied(obj: dict[str, Any], data: FixData) -> bool:
    return (obj.get("metadata") or {}).get("uid") == data.uid and plan.holds(
        obj, data.edits, "after"
    )


async def settle(caller: Caller, fix: Fix) -> Fix:
    """After "unknown": ask the cluster whether the change was made."""
    data = load(fix)
    if fix.status != "unknown" or data is None:
        return fix
    found = await _look(await caller.api(fix, APPLY), data)
    if found is None:
        raise HTTPException(status_code=502, detail="The cluster still does not answer")
    if _was_applied(found, data):
        fix.status, fix.verdict, fix.detail = "applied", "unknown", None
        outcome = "The change was made"
    else:
        fix.status, fix.data = "failed", None
        fix.detail = outcome = "The change was not made"
    await caller.session.commit()
    await caller.note(
        fix,
        APPLY,
        f"{fix.summary}. Looked again: {outcome[0].lower()}{outcome[1:]}",
        ok=fix.status == "applied",
    )
    return fix


async def start_check(session: AsyncSession, fix: Fix) -> bool:
    """Mark the fix as being checked. False when there is nothing to check, or a check runs."""
    if fix.status != "applied" or fix.data is None:
        return False
    started = await session.execute(
        update(Fix)
        .where(Fix.id == fix.id, Fix.status == "applied", Fix.verdict != "checking")
        .values(verdict="checking", verdict_detail=None)
    )
    await session.commit()
    await session.refresh(fix)
    return int(getattr(started, "rowcount", 0) or 0) == 1


async def undo(caller: Caller, fix: Fix, confirm: str | None) -> Fix:
    """Put the previous values back, if the fields still hold exactly what was applied."""
    session = caller.session
    await caller.allow(fix, UNDO, confirm, ask_name=True)
    if fix.status != "applied":
        await caller.refuse(fix, UNDO, 409, "There is nothing to undo here")
    data = load(fix)
    if data is None or not _undoable(fix, datetime.now(UTC)):
        await caller.refuse(fix, UNDO, 409, "It is too late to undo this fix here")
    api = await caller.api(fix, UNDO)
    if not await _claim(session, fix, "applied", "undoing"):
        await caller.refuse(fix, UNDO, 409, "Someone else is undoing this fix")

    back = [plan.Edit(at=e.at, before=e.after, after=e.before) for e in reversed(data.edits)]
    try:
        await _put_back(api, data, back)
    except RefusalError as exc:
        await _undo_failed(caller, fix, str(exc))
        raise HTTPException(status_code=exc.status, detail=exc.shown) from None
    except Exception as exc:
        why = describe_error(exc)
        found = await _look(api, data)
        if found is None or not _was_undone(found, data, back):
            await _undo_failed(caller, fix, why)
            raise HTTPException(status_code=502, detail=why) from None
    fix.status, fix.verdict, fix.data = "undone", None, None
    fix.undone_at, fix.undone_by = datetime.now(UTC), caller.user.username
    await session.commit()
    await caller.note(fix, UNDO, f"Undid: {fix.summary}", ok=True)
    return fix


async def _put_back(api: ApiClient, data: FixData, back: list[plan.Edit]) -> None:
    """The object's version moves with every status update, so undo is bound to the values: they
    are compared on a fresh read, and the patch to that read. A write in between is a new try."""
    for attempt in range(UNDO_TRIES):
        now = await _cluster(live.get, api, data.path)
        if not _was_applied(now, data):
            raise RefusalError(
                409,
                "It was changed again after this fix, so the previous values were not put back",
            )
        ops, _ = plan.patch(now, back)
        try:
            await _cluster(live.send, api, data.path, ops, dry_run=True, secret=data.typed)
            await _cluster(live.send, api, data.path, ops, secret=data.typed)
            return
        except RefusalError as exc:
            if exc.status != 409 or attempt == UNDO_TRIES - 1:
                raise


def _was_undone(obj: dict[str, Any], data: FixData, back: list[plan.Edit]) -> bool:
    return (obj.get("metadata") or {}).get("uid") == data.uid and plan.holds(obj, back, "after")


async def _undo_failed(caller: Caller, fix: Fix, why: str) -> None:
    fix.status = "applied"
    if fix.verdict == "checking":  # the check stops when an undo starts
        fix.verdict, fix.verdict_detail = "unknown", "The check was stopped by an undo that failed"
    await caller.session.commit()
    await caller.note(fix, UNDO, f"Undo of: {fix.summary}. Failed: {why}", ok=False)


async def hidden(
    session: AsyncSession,
    user: Principal,
    action: str,
    cluster_id: str,
    namespace: str | None,
    target: str | None,
) -> None:
    """Record an attempt on something the user may not even see."""
    await audit.record(
        session,
        user.username,
        action,
        target=target,
        cluster_id=cluster_id,
        namespace=namespace,
        detail="Refused: not in the user's projects",
        ok=False,
    )


async def get(session: AsyncSession, fix_id: str, org_id: str = DEFAULT_ORG) -> Fix | None:
    query = select(Fix).where(Fix.id == fix_id, Fix.org_id == org_id)
    return (await session.execute(query)).scalar_one_or_none()


async def of_incident(
    session: AsyncSession, investigation_id: str, incident_id: str, org_id: str = DEFAULT_ORG
) -> list[Fix]:
    query = (
        select(Fix)
        .where(
            Fix.org_id == org_id,
            Fix.investigation_id == investigation_id,
            Fix.incident_id == incident_id,
            Fix.status != "review",
        )
        .order_by(Fix.created_at.desc())
        .limit(10)
    )
    return list((await session.scalars(query)).all())


async def fail_interrupted(session: AsyncSession) -> None:
    """At startup: a restart cut these short. A change on its way may or may not have arrived."""
    stopped = "KubeiQ restarted before the cluster answered. The change may have been made"
    rows = await session.scalars(select(Fix).where(Fix.status.in_(["applying", "undoing"])))
    for fix in rows.all():
        undoing = fix.status == "undoing"
        fix.status = "applied" if undoing else "unknown"
        fix.applied_at = fix.applied_at or datetime.now(UTC)
        if not undoing:
            fix.detail = stopped
        session.add(_interrupted(fix, UNDO if undoing else APPLY, f"{fix.summary}. Unknown result"))
    await session.execute(
        update(Fix)
        .where(Fix.verdict == "checking")
        .values(verdict="unknown", verdict_detail="KubeiQ restarted while it was checking")
    )
    await session.commit()


def _interrupted(fix: Fix, action: str, detail: str) -> AuditEvent:
    return AuditEvent(
        username=fix.username,
        action=action,
        target=fix.target,
        cluster_id=fix.cluster_id,
        namespace=fix.namespace,
        detail=f"{detail}: KubeiQ restarted before the cluster answered",
        ok=False,
    )
