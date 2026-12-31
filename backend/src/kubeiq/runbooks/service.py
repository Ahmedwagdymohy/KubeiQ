"""Saving runbooks and finding the ones that fit an incident.

A runbook fits an incident by the kind of problem the rules name ("CrashLoopBackOff"), or by a
label of the alert that started the investigation. It is found when a report is read, so a
runbook written today also shows on yesterday's report.

What a model gets (``for_model``) is the same text, cut and redacted. It is guidance: the agent's
tools are read-only whatever a runbook says (ADR 0058).
"""

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from loguru import logger
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.db.models import DEFAULT_ORG, IntakeAlert, Runbook
from kubeiq.db.session import get_sessionmaker
from kubeiq.runbooks.models import MAX_RUNBOOKS, RunbookIn, RunbookOut, RunbookShown
from kubeiq.security.redaction import redact

MAX_SHOWN = 3  # runbooks beside one diagnosis
MAX_FOR_MODEL = 2
MAX_MODEL_CHARS = 4000  # of one runbook, in a prompt


class TooManyError(Exception):
    pass


def _value(kind: str, value: str) -> str:
    return value.lower() if kind == "problem" else value


def out(row: Runbook) -> RunbookOut:
    return RunbookOut(
        id=row.id,
        title=row.title,
        match_kind=row.match_kind,
        match_value=row.match_value,
        body=row.body,
        updated_by=row.updated_by,
        updated_at=row.updated_at,
    )


async def rows(session: AsyncSession) -> list[Runbook]:
    found = await session.scalars(
        select(Runbook).where(Runbook.org_id == DEFAULT_ORG).order_by(Runbook.title, Runbook.id)
    )
    return list(found.all())


async def create(session: AsyncSession, body: RunbookIn, by: str) -> Runbook:
    count = await session.scalar(
        select(func.count()).select_from(Runbook).where(Runbook.org_id == DEFAULT_ORG)
    )
    if (count or 0) >= MAX_RUNBOOKS:
        raise TooManyError(f"There are {MAX_RUNBOOKS} runbooks already. Remove one first")
    row = Runbook(
        title=body.title,
        match_kind=body.match_kind,
        match_value=body.match_value,
        body=body.body,
        updated_by=by,
    )
    session.add(row)
    await session.commit()
    return row


async def update(
    session: AsyncSession, runbook_id: str, body: RunbookIn, by: str
) -> Runbook | None:
    row = await session.get(Runbook, runbook_id)
    if row is None or row.org_id != DEFAULT_ORG:
        return None
    row.title, row.match_kind, row.match_value = body.title, body.match_kind, body.match_value
    row.body, row.updated_by, row.updated_at = body.body, by, datetime.now(UTC)
    await session.commit()
    return row


async def remove(session: AsyncSession, runbook_id: str) -> Runbook | None:
    row = await session.get(Runbook, runbook_id)
    if row is None or row.org_id != DEFAULT_ORG:
        return None
    await session.execute(delete(Runbook).where(Runbook.id == runbook_id))
    await session.commit()
    return row


def _shown(row: Runbook) -> RunbookShown:
    return RunbookShown(
        id=row.id,
        title=row.title,
        body=row.body,
        matched=row.match_value,
        updated_by=row.updated_by,
        updated_at=row.updated_at,
    )


async def alert_labels(session: AsyncSession, investigation_id: str) -> set[str]:
    """The labels of the alerts an investigation was started for, as ``name=value``."""
    found = await session.scalars(
        select(IntakeAlert.labels)
        .where(IntakeAlert.investigation_id == investigation_id)
        .limit(100)
    )
    labels: set[str] = set()
    for item in found.all():
        if isinstance(item, dict):
            labels.update(f"{name}={value}" for name, value in list(item.items())[:100])
    return labels


async def matching(
    session: AsyncSession, problems: dict[str, str | None], labels: Iterable[str] = ()
) -> dict[str, list[RunbookShown]]:
    """Runbooks by incident. ``problems``: incident id -> the kind of problem the rules named.
    A runbook for an alert label fits every incident of the investigation that alert started."""
    wanted = {p.lower() for p in problems.values() if p}
    labels = set(labels)
    if not wanted and not labels:
        return {}
    found = await session.scalars(
        select(Runbook)
        .where(Runbook.org_id == DEFAULT_ORG)
        .order_by(Runbook.match_kind.desc(), Runbook.updated_at.desc(), Runbook.id)
    )
    by_problem: dict[str, list[Runbook]] = {}
    by_label: list[Runbook] = []
    for row in found.all():
        if row.match_kind == "problem" and row.match_value.lower() in wanted:
            by_problem.setdefault(row.match_value.lower(), []).append(row)
        elif row.match_kind == "label" and row.match_value in labels:
            by_label.append(row)
    result: dict[str, list[RunbookShown]] = {}
    for incident, problem in problems.items():
        fitting = [*by_problem.get((problem or "").lower(), []), *by_label][:MAX_SHOWN]
        if fitting:
            result[incident] = [_shown(row) for row in fitting]
    return result


def for_model(shown: list[RunbookShown]) -> list[dict[str, Any]]:
    """What a model is told of the runbooks beside an incident: redacted, cut, and few."""
    return [
        {
            "title": redact(item.title),
            "for": item.matched,
            # Cut before it is redacted, with some text after the cut so that a secret cut in
            # half is still seen: the patterns are not meant for long input.
            "steps": redact(item.body[: MAX_MODEL_CHARS + 200])[:MAX_MODEL_CHARS],
        }
        for item in shown[:MAX_FOR_MODEL]
    ]


async def for_incidents(
    problems: dict[str, str | None], investigation_id: str | None
) -> dict[str, list[dict[str, Any]]]:
    """What a model may know of the team's runbooks, by incident. Never raises: an investigation
    goes on without them."""
    try:
        async with get_sessionmaker()() as session:
            labels = await alert_labels(session, investigation_id) if investigation_id else set()
            found = await matching(session, problems, labels)
    except Exception as exc:
        logger.warning("Runbooks not read: {}", type(exc).__name__)
        return {}
    return {incident: for_model(shown) for incident, shown in found.items()}
