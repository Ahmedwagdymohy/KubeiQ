"""What the AI concluded about problems the rules could not explain.

A conclusion that keeps coming back for the same signature is a candidate for a new rule. It is
shown to admins with what supports it, to copy or dismiss. Nothing here changes a diagnosis.
"""

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from loguru import logger
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.agent.diagnosis import Diagnosis
from kubeiq.auth.access import Access
from kubeiq.clusters import meta
from kubeiq.db.models import DEFAULT_ORG, AIConclusion
from kubeiq.investigations.report_text import markdown_block, markdown_code, markdown_text
from kubeiq.memory import service
from kubeiq.memory.models import RuleCandidate
from kubeiq.memory.signature import Signature, normalise, stable_workload
from kubeiq.security.text import tidy

MIN_TIMES = 3  # separate times of the problem that ended in the same conclusion
SAME = 0.5  # share of words two conclusions have in common to count as the same
MAX_PER_SIGNATURE = 20
MAX_PER_CLUSTER = 2000
MAX_TEXT = 400
MAX_ITEMS = 5
MAX_CANDIDATES = 50
_WORD = re.compile(r"[a-z0-9_][a-z0-9_.-]*[a-z0-9_]|[a-z0-9_]")
_FILLER = {"a", "an", "and", "are", "at", "by", "for", "in", "is", "of", "on", "the", "to", "with"}


@dataclass
class Concluded:
    diagnosis: Diagnosis
    source_id: str  # the investigation or the Watch incident it was made in
    occasion: str  # the Watch incident when there is one, so one outage counts once


def _clean(items: list[str]) -> list[str]:
    return [text[:MAX_TEXT] for item in items[:MAX_ITEMS] if (text := tidy(item))]


async def record(
    session: AsyncSession, cluster_id: str, found: list[Concluded], now: datetime
) -> None:
    found = [c for c in found if c.diagnosis.source == "ai" and c.diagnosis.signature]
    if not found or not (await service.load(session)).days:
        return
    for item in found:
        diagnosis, signature = item.diagnosis, item.diagnosis.signature
        if signature is None:
            continue
        rows = await _of(session, cluster_id, signature.id)
        if any(r.source_id == item.source_id for r in rows):
            continue
        parts = diagnosis.workload.split("/")
        session.add(
            AIConclusion(
                cluster_id=cluster_id,
                namespace=parts[1] if len(parts) == 3 else None,
                workload=stable_workload(diagnosis.workload),
                signature=signature.id,
                type=signature.type,
                reason=signature.reason,
                source_id=item.source_id,
                occasion=item.occasion,
                at=now,
                data={
                    "conclusion": tidy(diagnosis.root_cause)[:MAX_TEXT],
                    "fix": _clean(diagnosis.commands or diagnosis.fix_steps),
                    "evidence": _clean(diagnosis.evidence),
                    "confidence": diagnosis.confidence,
                },
                # Dismissed once is dismissed, until the problem itself is forgotten.
                dismissed=any(r.dismissed for r in rows),
            )
        )
        for old in rows[MAX_PER_SIGNATURE - 1 :]:
            await session.delete(old)
    await session.commit()
    extra = await session.scalars(
        select(AIConclusion.id)
        .where(AIConclusion.org_id == DEFAULT_ORG, AIConclusion.cluster_id == cluster_id)
        .order_by(AIConclusion.at.desc(), AIConclusion.id.desc())
        .offset(MAX_PER_CLUSTER)
        .limit(100)
    )
    if ids := list(extra.all()):
        await session.execute(delete(AIConclusion).where(AIConclusion.id.in_(ids)))
        await session.commit()


async def try_record(
    session: AsyncSession, cluster_id: str, found: list[Concluded], now: datetime
) -> None:
    """Never raises: the diagnosis is what matters."""
    try:
        await record(session, cluster_id, found, now)
    except Exception as exc:
        logger.warning("AI conclusions of {} not kept: {}", cluster_id, type(exc).__name__)
        await session.rollback()


async def _of(session: AsyncSession, cluster_id: str, signature: str) -> list[AIConclusion]:
    rows = await session.scalars(
        select(AIConclusion)
        .where(
            AIConclusion.org_id == DEFAULT_ORG,
            AIConclusion.cluster_id == cluster_id,
            AIConclusion.signature == signature,
        )
        .order_by(AIConclusion.at.desc(), AIConclusion.id.desc())
    )
    return list(rows.all())


def _words(text: str) -> set[str]:
    return set(_WORD.findall(normalise(text))) - _FILLER


def _agree(first: set[str], second: set[str]) -> bool:
    return bool(first | second) and len(first & second) / len(first | second) >= SAME


def _groups(rows: list[AIConclusion]) -> list[list[AIConclusion]]:
    """Rows that say the same, by the newest of each group."""
    groups: list[tuple[set[str], list[AIConclusion]]] = []
    for row in rows:
        words = _words(str(row.data.get("conclusion") or ""))
        for known, group in groups:
            if _agree(known, words):
                group.append(row)
                break
        else:
            groups.append((words, [row]))
    return [group for _, group in groups]


def _times(rows: list[AIConclusion]) -> int:
    return len({r.occasion for r in rows})


async def candidates(session: AsyncSession, access: Access, now: datetime) -> list[RuleCandidate]:
    """For admins. The most frequent first."""
    if not (await service.load(session)).days:
        return []
    stored = await session.scalars(
        select(AIConclusion)
        .where(AIConclusion.org_id == DEFAULT_ORG, AIConclusion.dismissed.is_(False))
        .order_by(AIConclusion.at.desc(), AIConclusion.id.desc())
    )
    problems: dict[tuple[str, str], list[AIConclusion]] = defaultdict(list)
    for row in stored.all():
        if service.may_read(access, row.cluster_id, row.namespace):
            problems[(row.cluster_id, row.signature)].append(row)
    found = []
    for rows in problems.values():
        groups = sorted(_groups(rows), key=_times, reverse=True)
        if _times(groups[0]) >= MIN_TIMES:
            found.append((groups[0], [g for g in groups[1:]], rows))
    found.sort(key=lambda f: (_times(f[0]), f[0][0].at), reverse=True)
    found = found[:MAX_CANDIDATES]
    asks = [
        service.Ask(
            key=f"{rows[0].cluster_id}\n{rows[0].signature}",
            cluster_id=rows[0].cluster_id,
            signature=Signature(
                id=rows[0].signature, pattern="", type=rows[0].type, reason=rows[0].reason
            ),
            before=now,
        )
        for _, _, rows in found
    ]
    memories = await service.recall(session, access, asks, now)
    names = {cid: row.display_name for cid, row in (await meta.all_rows(session)).items()}
    result = []
    for (agreed, other, rows), ask in zip(found, asks, strict=True):
        last, memory = agreed[0], memories.get(ask.key)
        data: dict[str, Any] = last.data
        candidate = RuleCandidate(
            cluster_id=last.cluster_id,
            cluster=names.get(last.cluster_id) or service.cluster_name(last.cluster_id),
            workload=last.workload,
            signature=last.signature,
            type=last.type,
            reason=last.reason,
            conclusion=data.get("conclusion") or "",
            times=_times(agreed),
            asked=_times(rows),
            first_at=agreed[-1].at,
            last_at=last.at,
            confidence=round(sum(int(r.data.get("confidence") or 0) for r in agreed) / len(agreed)),
            fix=data.get("fix") or [],
            evidence=data.get("evidence") or [],
            others=[str(g[0].data.get("conclusion") or "") for g in other[:3]],
            resolved=memory.text if memory else None,
        )
        candidate.text = _markdown(candidate)
        result.append(candidate)
    return result


def _markdown(c: RuleCandidate) -> str:
    """For an issue. All of it is model output or cluster text, so all of it is escaped."""
    matches = markdown_code(c.reason) if c.reason else "every problem of this kind"
    if "#" in c.reason:
        matches += ", where # differs each time"
    facts = [
        f"**Found as:** {markdown_text(c.type)}",
        f"**Matches:** {matches}",
        f"**Workload:** {markdown_code(c.workload)}",
        f"**Seen:** {c.times} of the {c.asked} times the AI looked at it, "
        f"{c.first_at:%Y-%m-%d} to {c.last_at:%Y-%m-%d}",
        f"**Confidence the AI gave:** {c.confidence}% on average",
    ]
    if c.resolved:
        facts.append(f"**How it ended:** {markdown_text(c.resolved)}")
    parts = [
        "## Rule Candidate",
        f"**The AI keeps concluding:** {markdown_text(c.conclusion)}",
        "\n".join(f"- {fact}" for fact in facts),
    ]
    if c.evidence:
        parts += ["### Evidence", markdown_block("\n".join(c.evidence))]
    if c.fix:
        parts += ["### Fix It Suggested", markdown_block("\n".join(c.fix))]
    if c.others:
        parts += [
            "### Other Conclusions",
            "\n".join(f"- {markdown_text(text)}" for text in c.others),
        ]
    return "\n\n".join(parts) + "\n"


async def dismiss(session: AsyncSession, cluster_id: str, signature: str) -> bool:
    result = await session.execute(
        update(AIConclusion)
        .where(
            AIConclusion.org_id == DEFAULT_ORG,
            AIConclusion.cluster_id == cluster_id,
            AIConclusion.signature == signature,
        )
        .values(dismissed=True)
        .returning(AIConclusion.id)
    )
    found = bool(result.all())
    await session.commit()
    return found
