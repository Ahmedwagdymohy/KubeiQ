"""The activity log as a file: CSV for people and spreadsheets, JSON Lines for machines."""

import csv
import io
import json
from collections.abc import AsyncIterator, Sequence
from datetime import datetime
from typing import Literal

from sqlalchemy import ColumnElement, and_, or_, select

from kubeiq.db.models import AuditEvent
from kubeiq.db.session import get_sessionmaker
from kubeiq_ee.audit import otlp
from kubeiq_ee.audit.events import Event, prepare

Format = Literal["csv", "jsonl", "otlp"]

BATCH = 500
COLUMNS = list(Event.model_fields)
# A spreadsheet runs a cell that starts with one of these, quoted or not. The last four are the
# full-width forms, which some versions of Excel also take.
_FORMULA = ("=", "+", "-", "@", "\t", "\r", "\n", "\uff1d", "\uff0b", "\uff0d", "\uff20")


def cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value).lower()
    text = str(value)
    # Spaces first do not stop every spreadsheet, so look behind them.
    return f"'{text}" if text.startswith(_FORMULA) or text.lstrip().startswith(_FORMULA) else text


def csv_line(values: Sequence[object]) -> str:
    out = io.StringIO()
    csv.writer(out, quoting=csv.QUOTE_ALL).writerow([cell(v) for v in values])
    return out.getvalue()


def _csv(event: Event) -> str:
    return csv_line(list(event.model_dump(mode="json").values()))


def _jsonl(event: Event) -> str:
    return event.model_dump_json() + "\n"


def between(since: datetime | None, until: datetime | None) -> list[ColumnElement[bool]]:
    """``until`` itself is outside, so two exports that touch share no event."""
    conditions = []
    if since:
        conditions.append(AuditEvent.created_at >= since)
    if until:
        conditions.append(AuditEvent.created_at < until)
    return conditions


async def lines(conditions: list[ColumnElement[bool]], kind: Format) -> AsyncIterator[str]:
    """Newest first, like the page. Each batch is its own short read that continues after the last
    event of the one before, so a long export holds no transaction and little memory."""
    if kind == "csv":
        yield csv_line(COLUMNS)
    after: list[ColumnElement[bool]] = []
    while True:
        async with get_sessionmaker()() as session:
            query = (
                select(AuditEvent)
                .where(*conditions, *after)
                .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
                .limit(BATCH)
            )
            rows = list(await session.scalars(query))
            if not rows:
                return
            if kind == "otlp":
                # One request per line, as OpenTelemetry's file format has it.
                records = await prepare(session, rows, otlp.record)
                chunk = [json.dumps(otlp.envelope(records), separators=(",", ":")) + "\n"]
            else:
                chunk = await prepare(session, rows, _csv if kind == "csv" else _jsonl)
        yield "".join(chunk)
        last = rows[-1]
        after = [
            or_(
                AuditEvent.created_at < last.created_at,
                and_(AuditEvent.created_at == last.created_at, AuditEvent.id < last.id),
            )
        ]
