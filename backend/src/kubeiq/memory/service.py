"""Remember how incidents ended, and tell it to whoever may know.

Watch sees whole clusters and its readers do not, so every memory is filtered when it is read:
``_episode`` is the only place a stored row becomes something people, tools or a model see, and it
takes the reader's access. What may not be shown leaves no trace: no count, no name, and the same
words as when nothing was recorded.
"""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from loguru import logger
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from kubeiq.auth.access import Access, Grant
from kubeiq.changes.service import ChangeFinder
from kubeiq.clusters import meta
from kubeiq.db.models import DEFAULT_ORG, AIConclusion, IncidentMemory, WatchIncident
from kubeiq.db.session import get_sessionmaker
from kubeiq.detectors.models import Certainty, Finding, Incident, Severity
from kubeiq.memory import fixes
from kubeiq.memory.models import (
    MAX_NOTE,
    Elsewhere,
    Episode,
    MemorySettings,
    Outcome,
    Recall,
    Step,
)
from kubeiq.memory.signature import Signature, signature_of
from kubeiq.security.text import tidy
from kubeiq.settings import repository

KEY = "memory"
MAX_PER_SIGNATURE = 50
MAX_PER_CLUSTER = 5000
MAX_EPISODES = 5  # shown with one incident
MAX_ELSEWHERE = 2
RELAPSE = timedelta(hours=1)
UNLISTED = timedelta(days=30)  # a cluster that vanished without being removed in KubeiQ
_CHUNK = 400


async def load(session: AsyncSession) -> MemorySettings:
    return MemorySettings(**(await repository.get_value(session, KEY) or {}))


async def save(session: AsyncSession, settings: MemorySettings) -> None:
    await repository.put_value(session, KEY, settings.model_dump())


# --- writing -------------------------------------------------------------------------------


def _as_incident(row: WatchIncident, signature: Signature) -> Incident:
    """The resolved incident in the shape the detectors gave it."""
    root = Finding(
        detector="memory",
        type=signature.type,
        severity=Severity(row.severity),
        resource=row.workload,
        summary=row.title,
        cause=row.root_cause,
        certainty=Certainty(signature.certainty),
        details={"container": signature.container} if signature.container else {},
    )
    return Incident(
        id=row.id, title=row.title, workload=row.workload, severity=root.severity, root=root
    )


@dataclass
class Ended:
    """A resolved Watch incident with what Watch knew about it."""

    row: WatchIncident
    signature: Signature
    began: datetime
    last_seen: datetime  # the last scan that found it


async def remember(
    session: AsyncSession,
    ended: list[Ended],
    finder: ChangeFinder,
    interval: timedelta,
    now: datetime,
) -> None:
    """Keep how these incidents ended. Called right after the scan that no longer found them."""
    if not ended or not (await load(session)).days:
        return
    asked = [(_as_incident(e.row, e.signature), e.began) for e in ended]
    looked = await finder.since(asked)
    for item, (incident, start) in zip(ended, asked, strict=True):
        row = item.row
        result = fixes.resolve(
            incident,
            looked.get(incident.id),
            finder.bundle,
            start,
            item.last_seen,
            now,
            interval,
        )
        session.add(
            IncidentMemory(
                cluster_id=row.cluster_id,
                namespace=row.namespace,
                workload=row.workload,
                signature=item.signature.id,
                pattern=item.signature.pattern,
                type=item.signature.type,
                reason=item.signature.reason,
                incident_id=row.id,
                started_at=start,
                resolved_at=now,
                outcome=result.outcome,
                steps=[s.model_dump(mode="json") for s in result.steps],
            )
        )
    await session.commit()
    await _trim(session, ended[0].row.cluster_id)


async def reopened(
    session: AsyncSession, cluster_id: str, signatures: set[str], now: datetime
) -> None:
    """A problem that is back within the hour was not fixed by what looked like the fix."""
    if not signatures:
        return
    rows = await session.scalars(
        select(IncidentMemory).where(
            IncidentMemory.org_id == DEFAULT_ORG,
            IncidentMemory.cluster_id == cluster_id,
            IncidentMemory.signature.in_(sorted(signatures)[:_CHUNK]),
            IncidentMemory.resolved_at >= now - RELAPSE,
        )
    )
    for row in rows.all():
        row.came_back = True
        if row.outcome == "fixed":
            row.outcome = "changed"
            row.steps = [{**s, "fixed_it": False} for s in row.steps]
    await session.commit()


async def _trim(session: AsyncSession, cluster_id: str) -> None:
    """Keep the newest, per problem and per cluster. A problem that comes and goes all day must
    not push out the time somebody wrote down what to do."""
    rows = await session.execute(
        select(
            IncidentMemory.id,
            IncidentMemory.signature,
            IncidentMemory.outcome,
            IncidentMemory.note.is_not(None),
        )
        .where(IncidentMemory.org_id == DEFAULT_ORG, IncidentMemory.cluster_id == cluster_id)
        .order_by(IncidentMemory.resolved_at.desc())
    )
    ranked = sorted(rows.all(), key=lambda r: (not r[3], r[2] != "fixed"))  # stable: newest first
    per_signature: dict[str, int] = defaultdict(int)
    drop, kept = [], 0
    for memory_id, signature, _, _ in ranked:
        per_signature[signature] += 1
        if per_signature[signature] > MAX_PER_SIGNATURE or kept >= MAX_PER_CLUSTER:
            drop.append(memory_id)
        else:
            kept += 1
    for start in range(0, len(drop), _CHUNK):
        part = drop[start : start + _CHUNK]
        await session.execute(delete(IncidentMemory).where(IncidentMemory.id.in_(part)))
    await session.commit()


async def prune(session: AsyncSession, now: datetime, listed: set[str] | None = None) -> None:
    """Forget what is older than the setting, and clusters gone for a while. A cluster that is
    hidden, or missing for a moment because a file could not be read, keeps its memory."""
    days = (await load(session)).days
    await session.execute(
        delete(IncidentMemory).where(IncidentMemory.resolved_at <= now - timedelta(days=days))
    )
    await session.execute(delete(AIConclusion).where(AIConclusion.at <= now - timedelta(days=days)))
    if listed:
        old = now - UNLISTED
        gone = IncidentMemory.cluster_id.not_in(listed)
        recent = select(IncidentMemory.cluster_id).where(gone, IncidentMemory.resolved_at > old)
        have = await session.scalars(select(IncidentMemory.cluster_id).where(gone).distinct())
        await _forget(session, set(have.all()) - set((await session.scalars(recent)).all()))
    await session.commit()


async def forget_unlisted(session: AsyncSession, listed: set[str]) -> None:
    """Every cluster but these was removed from KubeiQ."""
    for table in (IncidentMemory, AIConclusion):
        have = await session.scalars(select(table.cluster_id).distinct())
        await _forget(session, set(have.all()) - listed)
    await session.commit()


async def forget_clusters(session: AsyncSession, cluster_ids: Iterable[str]) -> None:
    """These clusters were removed from KubeiQ."""
    await _forget(session, cluster_ids)
    await session.commit()


async def _forget(session: AsyncSession, cluster_ids: Iterable[str]) -> None:
    ids = sorted(cluster_ids)
    for start in range(0, len(ids), _CHUNK):
        part = ids[start : start + _CHUNK]
        for table in (IncidentMemory, AIConclusion):
            await session.execute(delete(table).where(table.cluster_id.in_(part)))


# --- reading -------------------------------------------------------------------------------


@dataclass
class Ask:
    """An incident somebody is looking at."""

    key: str
    cluster_id: str
    signature: Signature | None
    before: datetime  # earlier times are the ones over by then


def within(cluster_id: str, namespace: str | None) -> Access:
    """The access of a reader that is not a person: an alert channel, or a model whose answer
    everybody who may read this namespace will see."""
    # A cluster-wide incident (a node) is only for who may read the whole cluster.
    names = frozenset({namespace}) if namespace else None
    return Access(grants=(Grant(cluster_id=cluster_id, namespaces=names, role="viewer"),))


def may_read(access: Access, cluster_id: str, namespace: str | None) -> bool:
    clusters = access.clusters("investigate")
    return (clusters is None or cluster_id in clusters) and access.can(
        "investigate", cluster_id, namespace
    )


def _day(value: datetime, now: datetime) -> str:
    at, today = value.astimezone(UTC), now.astimezone(UTC)
    if at.date() == today.date():
        return f"today at {at:%H:%M} UTC"
    return f"on {at.day} {at:%b}" + ("" if at.year == today.year else f" {at.year}")


def _lower(text: str) -> str:
    return text[0].lower() + text[1:] if text.startswith(("The ", "Key ", "Node ")) else text


def _ending(outcome: Outcome, steps: list[Step], whole: bool) -> str:
    """How it ended, without when: "fixed by raising the memory limit to 512Mi"."""
    if outcome == "fixed":
        return f"by {steps[0].how}"
    if outcome == "removed":
        return f"when {steps[0].title}"
    if outcome == "changed":
        more = len(steps) - 1
        rest = f" and {more} other change{'' if more == 1 else 's'}" if more else ""
        return f"after {_lower(steps[0].title)}{rest}"
    # Somebody who may not read the whole cluster is not told that nothing was seen: something
    # was, perhaps, that is not theirs to know about. They get the same words either way.
    return "with no change that explains it" if whole else ""


_VERB = {"fixed": "fixed", "changed": "resolved", "removed": "ended", "unknown": "resolved"}


def _episode(row: IncidentMemory, access: Access) -> Episode | None:
    if not may_read(access, row.cluster_id, row.namespace):
        return None
    everything = [Step.model_validate(s) for s in row.steps or []]
    steps = [s for s in everything if may_read(access, row.cluster_id, s.namespace)]
    outcome: Outcome = row.outcome  # type: ignore[assignment]
    if outcome == "fixed" and not any(s.fixed_it for s in steps):
        # Without the fix the rest would read as if it could have been one of them.
        steps, outcome = [], "unknown"
    elif outcome in {"changed", "removed"} and not steps:
        outcome = "unknown"
    ending = _ending(outcome, steps, may_read(access, row.cluster_id, None))
    return Episode(
        id=row.id,
        cluster_id=row.cluster_id,
        namespace=row.namespace,
        workload=row.workload,
        started_at=row.started_at,
        resolved_at=row.resolved_at,
        outcome=outcome,
        came_back=row.came_back,
        summary=_capital(f"{_VERB[outcome]} {ending}".rstrip()),
        steps=steps,
        note=tidy(row.note)[:MAX_NOTE] if row.note else None,
        note_by=row.note_by if row.note else None,
        note_at=row.note_at if row.note else None,
        can_edit=access.can("notes", row.cluster_id, row.namespace),
    )


def _last(episode: Episode, now: datetime) -> str:
    ending = episode.summary.partition(" ")[2]
    comma = "," if ending.startswith(("after", "when", "with")) else ""
    text = f"{_VERB[episode.outcome]} {_day(episode.resolved_at, now)}"
    return f"{text}{comma} {ending}" if ending else text


def _sentence(episodes: list[Episode], now: datetime) -> str:
    """Newest first: "Seen 3 times before. Last fixed on 12 Nov by ..."."""
    times, last = len(episodes), episodes[0]
    if times >= MAX_PER_SIGNATURE:
        seen = f"Seen at least {times} times before"
    else:
        seen = "Seen once before" if times == 1 else f"Seen {times} times before"
    text = f"{seen}. Last {_last(last, now)}"
    if last.came_back:
        text += ". It came back within the hour"
    if last.outcome != "fixed":
        fixed = next((e for e in episodes[1:] if e.outcome == "fixed"), None)
        if fixed:
            text += f". {_capital(_last(fixed, now))}"
    if any(e.note for e in episodes):
        who = next(e.note_by for e in episodes if e.note)
        text += f". There is a note from {who or 'the team'}"
    return text


def _capital(text: str) -> str:
    return text[0].upper() + text[1:]


async def recall(
    session: AsyncSession, access: Access, asks: list[Ask], now: datetime | None = None
) -> dict[str, Recall]:
    """What earlier times say, per ask that has any, as far as this reader may know."""
    now = now or datetime.now(UTC)
    signed = [(a, a.signature) for a in asks if a.signature is not None]
    if not signed or not (await load(session)).days:
        return {}
    same: dict[tuple[str, str], list[IncidentMemory]] = defaultdict(list)
    for row in await _rows(session, IncidentMemory.signature, {s.id for _, s in signed}):
        same[(row.cluster_id, row.signature)].append(row)

    found: dict[str, Recall] = {}
    unanswered = []
    for ask, signature in signed:
        rows = same.get((ask.cluster_id, signature.id), [])
        episodes = [
            episode
            for row in rows
            if row.resolved_at <= ask.before and (episode := _episode(row, access)) is not None
        ]
        if episodes:
            found[ask.key] = Recall(
                times=len(episodes),
                text=_sentence(episodes, now),
                episodes=_worth_showing(episodes),
            )
        if not any(e.outcome == "fixed" or e.note for e in episodes):
            unanswered.append((ask, signature))
    for key, hints in (await _elsewhere(session, access, unanswered, now)).items():
        found.setdefault(key, Recall(times=0, text=None)).elsewhere = hints
    return found


async def _rows(
    session: AsyncSession, column: InstrumentedAttribute[str], values: set[str]
) -> list[IncidentMemory]:
    """Newest first."""
    wanted = sorted(values)
    rows: list[IncidentMemory] = []
    for start in range(0, len(wanted), _CHUNK):
        found = await session.scalars(
            select(IncidentMemory).where(
                IncidentMemory.org_id == DEFAULT_ORG,
                column.in_(wanted[start : start + _CHUNK]),
            )
        )
        rows += found.all()
    return sorted(rows, key=lambda r: r.resolved_at, reverse=True)


def _worth_showing(episodes: list[Episode]) -> list[Episode]:
    """The newest, and always the newest that was fixed and the newest with a note."""
    must = [
        next((e for e in episodes if e.outcome == "fixed"), None),
        next((e for e in episodes if e.note), None),
    ]
    ids = {e.id for e in must if e is not None}
    for episode in episodes:
        if len(ids) >= MAX_EPISODES:
            break
        ids.add(episode.id)
    return [e for e in episodes if e.id in ids]


async def _elsewhere(
    session: AsyncSession, access: Access, asks: list[tuple[Ask, Signature]], now: datetime
) -> dict[str, list[Elsewhere]]:
    """The same problem on a workload of the same name, where somebody found an answer."""
    if not asks:
        return {}
    rows = await _rows(session, IncidentMemory.pattern, {s.pattern for _, s in asks})
    if not rows:
        return {}
    names = {cid: row.display_name for cid, row in (await meta.all_rows(session)).items()}
    found: dict[str, list[Elsewhere]] = {}
    for ask, signature in asks:
        hints: list[Elsewhere] = []
        places: set[tuple[str, str]] = set()
        for row in rows:
            place = (row.cluster_id, row.workload)
            if (
                row.pattern != signature.pattern
                or (row.cluster_id, row.signature) == (ask.cluster_id, signature.id)
                or row.resolved_at > ask.before
                or place in places
                or (episode := _episode(row, access)) is None
                or not (episode.outcome == "fixed" or episode.note)
            ):
                continue
            places.add(place)
            hints.append(_hint(episode, ask, names.get(row.cluster_id), now))
            if len(hints) >= MAX_ELSEWHERE:
                break
        if hints:
            found[ask.key] = hints
    return found


def cluster_name(cluster_id: str) -> str:
    """For a cluster nobody named: "upload:file/staging" is staging."""
    return cluster_id.split(":", 1)[-1].split("/")[-1]


def _hint(episode: Episode, ask: Ask, cluster: str | None, now: datetime) -> Elsewhere:
    where = f"namespace {episode.namespace}" if episode.namespace else "another place"
    if episode.cluster_id != ask.cluster_id:
        where += f" of cluster {tidy(cluster or cluster_name(episode.cluster_id))}"
    text = f"Elsewhere, in {where}, the same problem was {_last(episode, now)}"
    if episode.note:
        text += f". There is a note from {episode.note_by or 'the team'}"
    return Elsewhere(text=text, episode=episode)


async def endings(
    session: AsyncSession, access: Access, incident_ids: list[str]
) -> dict[str, Episode]:
    """How these resolved incidents ended, by incident."""
    found = await _rows(session, IncidentMemory.incident_id, set(incident_ids))
    return {
        row.incident_id: episode for row in found if (episode := _episode(row, access)) is not None
    }


async def get(session: AsyncSession, access: Access, memory_id: str) -> Episode | None:
    row = await session.get(IncidentMemory, memory_id)
    return _episode(row, access) if row is not None and row.org_id == DEFAULT_ORG else None


async def set_note(session: AsyncSession, memory_id: str, note: str, by: str) -> None:
    """The caller has checked that ``by`` may write notes there."""
    row = await session.get(IncidentMemory, memory_id)
    if row is None:
        return
    text = tidy(note)[:MAX_NOTE]
    row.note, row.note_by, row.note_at = (text, by, datetime.now(UTC)) if text else (None,) * 3
    await session.commit()


async def seen_before(
    cluster_id: str, incidents: list[Incident], now: datetime
) -> dict[str, dict[str, Any]]:
    """What a model may know about earlier times of these incidents, by incident. Never raises."""
    found: dict[str, dict[str, Any]] = {}
    try:
        async with get_sessionmaker()() as session:
            for incident in incidents:
                parts = incident.workload.split("/")
                namespace = parts[1] if len(parts) == 3 else None
                ask = Ask(incident.id, cluster_id, signature_of(incident), now)
                recalled = await recall(session, within(cluster_id, namespace), [ask], now)
                if view := for_model(recalled.get(incident.id)):
                    found[incident.id] = view
    except Exception as exc:
        logger.warning("Memory of {} not read: {}", cluster_id, type(exc).__name__)
    return found


def for_model(recall: Recall | None) -> dict[str, Any] | None:
    """The part of a recall a model is given. Built with ``within``, so it holds nothing that
    other readers of the same answer may not see. Redacted again with the rest of the prompt."""
    if recall is None or not recall.times:
        return None
    return {
        "summary": recall.text,
        "earlier": [
            {
                "ended": e.resolved_at.date().isoformat(),
                "how": e.summary,
                "note_by_a_person": tidy(e.note)[:MAX_NOTE] if e.note else None,
            }
            for e in recall.episodes[:3]
        ],
    }
