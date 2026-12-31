"""Saved log sources: add, change, remove, test, and read history from the one that covers a
cluster (ADR 0056). The secret is write-only: no answer, log line or audit record holds it."""

import asyncio
import base64
import json
import re
import time
from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.db.models import DEFAULT_ORG, LogSource
from kubeiq.logsources import http, queries
from kubeiq.logsources.http import SourceError
from kubeiq.logsources.models import (
    DEFAULT_FIELDS,
    KIND_NAMES,
    Coverage,
    Fields,
    History,
    HistoryLine,
    HistoryQuery,
    LogSourceIn,
    LogSourceOut,
    TestResult,
)
from kubeiq.settings.crypto import SecretError, decrypt, encrypt

MAX_SOURCES = 20
SECONDS = 10.0  # one request, all of it
MAX_BYTES = 8 * 1024 * 1024  # of one answer
MAX_DETAIL = 300
LOKI_ROUNDS = 4  # requests for one read, when Loki cuts its streams unevenly
AGAIN = "Enter the password or token again: the address or the sign-in changed"

MAX_VALUES = 20  # of the cluster label, asked for and shown by Test
# Where the usual shippers put the cluster's name, to notice a store that holds several.
USUAL_CLUSTER_LABELS = ("cluster", "cluster_name", "k8s_cluster_name", "kubernetes_cluster")
USUAL_CLUSTER_FIELDS = (
    "kubernetes.cluster_name",
    "orchestrator.cluster.name",
    "k8s.cluster.name",
    "cluster_name",
    "cluster",
)
NO_LABEL = (
    "It covers more than one cluster and has no label that tells them apart, so it is not "
    "used. Edit it and set the cluster's label, or name one cluster only"
)
NO_VALUES = (
    "It has one value of the cluster's label for several clusters, so it is not used. "
    "Edit it and give each cluster its own value"
)

_TOKEN = re.compile(r"^[\x21-\x7e]+$")


class LogSourceError(ValueError):
    """What was entered cannot be saved; the message is for the admin."""


async def rows(session: AsyncSession) -> list[LogSource]:
    query = select(LogSource).where(LogSource.org_id == DEFAULT_ORG).order_by(LogSource.name)
    return list((await session.execute(query)).scalars())


def fields_of(row: LogSource) -> Fields:
    try:
        return Fields.model_validate(row.fields)
    except ValueError:
        return DEFAULT_FIELDS[row.kind]


def label_value(row: LogSource, cluster_id: str) -> str | None:
    """The value of the cluster's label that a read about ``cluster_id`` is narrowed to. None
    when the source has no such label, which is only right for a source that names this one
    cluster. ``SourceError`` when the source must not be asked about this cluster: it does not
    cover it, or it cannot tell it from the others. Never a guess."""
    clusters = list(row.clusters or [])
    if clusters and cluster_id not in clusters:
        raise SourceError("It does not cover this cluster")
    if not row.cluster_field:
        if len(clusters) == 1:
            return None
        raise SourceError(NO_LABEL)
    saved = row.cluster_values
    if isinstance(saved, dict):
        # Saved with a value per cluster. For every cluster: its ID unless it was given one.
        value = saved.get(cluster_id) or (None if clusters else cluster_id)
        if cluster_id not in saved and cluster_id in saved.values():
            value = None  # its ID is the value another cluster was given
    else:
        # From before values were kept per cluster: one value, right for one cluster at most.
        value = row.cluster_value if len(clusters) == 1 else None
    if not value or not isinstance(value, str):
        raise SourceError(NO_VALUES)
    return value


def shown_values(row: LogSource) -> dict[str, str]:
    """The values as the form shows them."""
    if not row.cluster_field:
        return {}
    if isinstance(row.cluster_values, dict):
        return {str(k): str(v) for k, v in row.cluster_values.items()}
    clusters = list(row.clusters or [])
    return {clusters[0]: row.cluster_value} if len(clusters) == 1 and row.cluster_value else {}


def problem(row: LogSource) -> str | None:
    """Why a saved source answers for no cluster, for Settings."""
    clusters = list(row.clusters or [])
    if len(clusters) == 1:
        try:
            label_value(row, clusters[0])
        except SourceError as exc:
            return str(exc)
        return None
    if not row.cluster_field:
        return NO_LABEL
    return None if isinstance(row.cluster_values, dict) else NO_VALUES


def view(row: LogSource) -> LogSourceOut:
    return LogSourceOut(
        id=row.id,
        name=row.name,
        kind=row.kind,
        url=row.url,
        auth=row.auth,
        username=row.username,
        secret_set=bool(row.secret),
        tenant=row.tenant,
        index=row.index_pattern,
        clusters=list(row.clusters or []),
        fields=fields_of(row),
        cluster_field=row.cluster_field,
        cluster_values=shown_values(row),
        problem=problem(row),
        ca_cert=row.ca_cert,
        created_by=row.created_by,
        updated_at=row.updated_at,
    )


async def find(session: AsyncSession, source_id: str) -> LogSource | None:
    row = await session.get(LogSource, source_id)
    return row if row is not None and row.org_id == DEFAULT_ORG else None


async def _filled(body: LogSourceIn, saved: LogSource | None) -> LogSource:
    """A row with what was entered, not attached to the database. ``LogSourceError`` when it
    cannot be used. The address is resolved here, so a metadata address is refused on saving."""
    url = body.url.strip().rstrip("/")
    try:
        await asyncio.to_thread(http.check, url)
    except SourceError as exc:
        raise LogSourceError(str(exc)) from None
    secret: str | None = None
    if body.auth != "none":
        typed = body.secret.get_secret_value().strip() if body.secret is not None else None
        if typed is None:
            # A write-only secret must not be readable by pointing it at another server.
            if saved is None or not saved.secret:
                raise LogSourceError("Enter the password or token")
            if saved.auth != body.auth or http.origin(saved.url) != http.origin(url):
                raise LogSourceError(AGAIN)
            secret = saved.secret
        else:
            if body.auth == "bearer" and not _TOKEN.match(typed):
                raise LogSourceError("The token holds characters that are not allowed")
            if not typed or "\n" in typed or "\r" in typed:
                raise LogSourceError("Enter the password or token")
            secret = encrypt(typed)
    if body.ca_cert and "-----BEGIN CERTIFICATE-----" not in body.ca_cert:
        raise LogSourceError("The CA certificate must be in PEM form (-----BEGIN CERTIFICATE-----)")
    return LogSource(
        org_id=DEFAULT_ORG,
        name=body.name,
        kind=body.kind,
        url=url,
        auth=body.auth,
        username=body.username,
        secret=secret,
        tenant=body.tenant,
        index_pattern=body.index,
        clusters=sorted(set(body.clusters)),
        fields=(body.fields or DEFAULT_FIELDS[body.kind]).model_dump(),
        cluster_field=body.cluster_field,
        cluster_value=None,
        cluster_values=dict(body.cluster_values),
        ca_cert=body.ca_cert,
        created_by=saved.created_by if saved else "",
    )


_COPIED = (
    "name",
    "kind",
    "url",
    "auth",
    "username",
    "secret",
    "tenant",
    "index_pattern",
    "clusters",
    "fields",
    "cluster_field",
    "cluster_value",
    "cluster_values",
    "ca_cert",
)


async def save(
    session: AsyncSession, body: LogSourceIn, by: str, source_id: str | None = None
) -> tuple[LogSource, bool]:
    """Add a source, or change one. True when it is new. ``LookupError`` for an unknown id."""
    row = await find(session, source_id) if source_id else None
    if source_id and row is None:
        raise LookupError("There is no such log source")
    existing = await rows(session)
    if row is None and len(existing) >= MAX_SOURCES:
        raise LogSourceError(f"There are {MAX_SOURCES} log sources, the most allowed")
    if any(r.name.lower() == body.name.lower() and r is not row for r in existing):
        raise LogSourceError("Another log source has this name")
    filled = await _filled(body, row)
    if row is None:
        filled.created_by = by
        session.add(filled)
        await session.commit()
        return filled, True
    for name in _COPIED:
        setattr(row, name, getattr(filled, name))
    row.updated_at = datetime.now(UTC)
    await session.commit()
    return row, False


async def remove(session: AsyncSession, source_id: str) -> LogSource | None:
    row = await find(session, source_id)
    if row is not None:
        await session.delete(row)
        await session.commit()
    return row


async def count(session: AsyncSession) -> int:
    query = select(func.count()).select_from(LogSource).where(LogSource.org_id == DEFAULT_ORG)
    return (await session.execute(query)).scalar() or 0


async def covering(session: AsyncSession, cluster_id: str) -> LogSource | None:
    """The source to ask about a cluster: one that names it, else one for every cluster. Never
    one that could not tell this cluster's logs from another's (``label_value``)."""
    found = [row for row in await rows(session) if _answers_for(row, cluster_id)]
    named = [r for r in found if r.clusters]
    return (named or found)[0] if found else None


def _answers_for(row: LogSource, cluster_id: str) -> bool:
    try:
        label_value(row, cluster_id)
    except SourceError:
        return False
    return True


async def coverage(session: AsyncSession, cluster_id: str) -> Coverage:
    row = await covering(session, cluster_id)
    if row is None:
        return Coverage(covered=False)
    return Coverage(covered=True, name=row.name, kind=row.kind)


# ---------- Asking the store ----------


def _headers(row: LogSource) -> dict[str, str]:
    """Raises ``SourceError`` when the saved secret cannot be read."""
    headers = {"Accept": "application/json"}
    if row.auth != "none":
        try:
            secret = decrypt(row.secret or "")
        except SecretError:
            raise SourceError("Its saved password cannot be read. Enter it again") from None
        if row.auth == "basic":
            pair = f"{row.username or ''}:{secret}".encode()
            headers["Authorization"] = "Basic " + base64.b64encode(pair).decode()
        else:
            headers["Authorization"] = f"Bearer {secret}"
    if row.kind == "loki" and row.tenant:
        headers["X-Scope-OrgID"] = row.tenant
    return headers


def _shape(row: LogSource, cluster_id: str | None = None) -> queries.Source:
    """How to ask ``row`` about one cluster. With no cluster (Test): the index only, and a
    history query built from it is refused (``queries.Source.cluster``)."""
    return queries.Source(
        kind=row.kind,
        fields=fields_of(row),
        index=row.index_pattern,
        cluster_field=row.cluster_field,
        cluster_value=label_value(row, cluster_id) if cluster_id is not None else None,
    )


def _said(body: bytes) -> str | None:
    """What the store said about an error, short and on one line. For the admin only."""
    text = body[:4000].decode("utf-8", errors="replace")
    try:
        data = json.loads(text)
        error = data.get("error") if isinstance(data, dict) else None
        if isinstance(error, dict):
            text = str(error.get("reason") or error.get("type") or text)
        elif isinstance(error, str):
            text = error
        elif isinstance(data, dict) and isinstance(data.get("message"), str):
            text = data["message"]
    except ValueError:
        pass
    text = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    return text[:MAX_DETAIL] or None


class RefusedError(SourceError):
    """The store answered, but not with what was asked for."""

    def __init__(self, message: str, detail: str | None = None) -> None:
        super().__init__(message)
        self.detail = detail


def _send(row: LogSource, request: queries.Request) -> bytes:
    """One request to the source (blocking). The body of a 200 answer, or ``SourceError``."""
    headers = _headers(row)
    if request.body is not None:
        headers["Content-Type"] = "application/json"
    answer = http.call(
        request.method,
        row.url,
        request.path,
        headers,
        request.body,
        ca_cert=row.ca_cert,
        seconds=SECONDS,
        max_bytes=MAX_BYTES,
    )
    name = KIND_NAMES[row.kind]
    if answer.status == 200:
        return answer.body
    said = _said(answer.body)
    if 300 <= answer.status < 400:
        raise RefusedError("The address redirects elsewhere. Use the final address")
    if answer.status == 401:
        hint = (
            ". A Loki with tenants also needs the tenant ID"
            if row.kind == "loki" and not row.tenant
            else ""
        )
        raise RefusedError(f"{name} refused the sign-in (401). Check the credentials{hint}", said)
    if answer.status == 403:
        raise RefusedError(f"{name} does not allow this account to read these logs (403)", said)
    if answer.status == 404:
        raise RefusedError(
            f"There is no {name} API at this address (404). Check the address and its path", said
        )
    if answer.status == 429:
        raise RefusedError(f"{name} is busy and refused the request (429). Try again later", said)
    if answer.status == 400:
        raise RefusedError(f"{name} did not accept the query (400)", said)
    raise RefusedError(f"{name} answered with an error ({answer.status})", said)


def _read_loki(
    row: LogSource, shape: queries.Source, query: HistoryQuery
) -> tuple[list[HistoryLine], bool]:
    """(the newest lines of the range, whether the range holds more than these).

    An answer under the limit is everything in its window. An answer over it is not simply the
    newest lines: on Loki 3.3, a range that crossed its query split came back with an hour of
    warnings and only the last half hour of the lines between them. So an answer over the limit
    is used only to find a shorter window, from the moment every stream in it reaches back to,
    and that window is asked for again. Fewer lines than the limit with none missing between
    them is the better answer.
    """
    kept: list[HistoryLine] = []
    after: int | None = None  # the window asked for is [after, before)
    before: int | None = None
    guess: list[HistoryLine] = []
    began = time.monotonic()
    for attempt in range(LOKI_ROUNDS):
        want = query.limit - len(kept)
        request = queries.loki_request(shape, query, after=after, before=before, limit=want)
        try:
            lines = queries.loki_streams(_send(row, request), shape, query)
        except SourceError:
            if attempt == 0:
                raise
            break  # what the answers so far gave is kept
        found = [line for stream in lines for line in stream]
        slow = time.monotonic() - began > SECONDS / 2  # a slow store is not asked for more
        if len(found) <= want:
            kept += found
            if after is None:
                return kept, bool(before)  # back to the start of the range
            if slow or len(kept) >= query.limit // 2:
                break
            after, before = None, after  # go on with the time before this window
            continue
        # Every stream in the answer has its newest lines, so from the latest of their first
        # lines on, nothing is missing. Of those, as many as fit are asked for again.
        cut = max(min(line.at for line in stream) for stream in lines)
        guess = sorted((line for line in found if line.at >= cut), key=lambda line: line.at)
        guess = guess[-want:]
        if slow or (after is not None and guess[0].at <= after):
            break  # or this many lines in one moment: no shorter window
        after = guess[0].at
    return kept or guess, True


def read(row: LogSource, query: HistoryQuery, cluster_id: str) -> History:
    """The newest ``query.limit`` lines of the range in one cluster, oldest first (blocking).
    ``SourceError`` when the source cannot tell that cluster from the others it holds."""
    shape = _shape(row, cluster_id)
    name = KIND_NAMES[row.kind]
    try:
        if row.kind == "loki":
            lines, truncated = _read_loki(row, shape, query)
        else:
            request = queries.search_request(shape, queries.search_body(shape, query))
            lines = queries.search_lines(_send(row, request), shape, query)
            truncated = len(lines) > query.limit
    except (ValueError, KeyError, TypeError, IndexError):
        raise SourceError(f"The answer is not one {name} gives. Check the address") from None
    lines.sort(key=lambda line: line.at)
    return History(
        source=row.name,
        kind=row.kind,
        lines=lines[-query.limit :],
        truncated=truncated,
    )


async def history(row: LogSource, query: HistoryQuery, cluster_id: str) -> History:
    return await asyncio.to_thread(read, row, query, cluster_id)


def _test(row: LogSource) -> TestResult:
    """Ask the store something small and say plainly what is wrong (blocking)."""
    name = KIND_NAMES[row.kind]
    now = datetime.now(UTC)
    fields = fields_of(row)
    try:
        if row.kind == "loki":
            body = _send(row, queries.loki_labels_request(now - timedelta(hours=24), now))
            labels = json.loads(body).get("data") or []
            if not isinstance(labels, list):
                raise ValueError
            if not labels:
                return TestResult(
                    ok=False,
                    message="Loki answered, but it has no logs from the last 24 hours",
                )
            wanted = [fields.namespace, fields.pod, fields.container, row.cluster_field]
            missing = [n for n in wanted if n and n not in labels]
            if missing:
                has = ", ".join(sorted(str(x) for x in labels)[:30])
                return TestResult(
                    ok=False,
                    message=(
                        f"Loki answered, but it has no label {' or '.join(missing)}. "
                        "Set the labels to the ones your logs carry"
                    ),
                    detail=f"Its labels: {has}",
                )
            return TestResult(
                ok=True,
                message="Loki answered and has these labels",
                warning=_mixing(row, [str(x) for x in labels], now),
            )
        probe = {
            "size": 1,
            "sort": [{fields.timestamp: {"order": "desc", "unmapped_type": "date"}}],
            "query": {"range": {fields.timestamp: {"gte": "now-24h"}}},
            "track_total_hits": False,
            "timeout": f"{queries.SERVER_SECONDS}s",
        }
        body = _send(row, queries.search_request(_shape(row), probe))
        hits = json.loads(body)["hits"]["hits"]
        if not hits:
            return TestResult(
                ok=False,
                message=(
                    f"{name} answered, but {row.index_pattern} has no documents from the last "
                    f"24 hours with the time in {fields.timestamp}. Check the index and that field"
                ),
            )
        document = hits[0].get("_source") or {}
        needed = [fields.namespace, fields.pod, fields.container, fields.message]
        needed += [row.cluster_field] if row.cluster_field else []
        missing = [n for n in needed if queries.dig(document, n) is None]
        if fields.message in missing and queries.dig(document, "log") is not None:
            missing.remove(fields.message)
        if missing:
            return TestResult(
                ok=False,
                message=(
                    f"{name} answered, but its newest document has no field "
                    f"{' or '.join(missing)}. Set the fields to the ones your logs carry"
                ),
                detail="Its fields: " + ", ".join(sorted(_flat(document))[:30]),
            )
        return TestResult(
            ok=True,
            message=f"{name} answered and the newest document fits",
            warning=_mixing(row, _flat(document), now),
        )
    except http.SourceError as exc:
        return TestResult(ok=False, message=str(exc), detail=getattr(exc, "detail", None))
    except (ValueError, KeyError, TypeError, IndexError):
        return TestResult(
            ok=False, message=f"The answer is not one {name} gives. Check the address"
        )


def _mixing(row: LogSource, names: list[str], now: datetime) -> str | None:
    """What Test adds when reads could mix clusters or find nothing: the store holds several
    clusters and the source has no cluster label, or a cluster's value is not one the store
    has. Best effort from at most ``MAX_VALUES`` values; a store that will not say gives None."""
    usual = USUAL_CLUSTER_LABELS if row.kind == "loki" else USUAL_CLUSTER_FIELDS
    label = row.cluster_field or next((n for n in usual if n in names), None)
    if not label:
        return None
    try:
        has = _values(row, label, now)
    except (SourceError, ValueError, KeyError, TypeError, AttributeError):
        return None
    listed = ", ".join(_plain(value) for value in has[:MAX_VALUES])
    listed += " and more" if len(has) > MAX_VALUES else ""
    what = "label" if row.kind == "loki" else "field"
    if not row.cluster_field:
        if len(has) < 2:
            return None
        return (
            f"This store holds logs of several clusters ({what} {label}: {listed}). Without "
            f"it a read also matches pods of the same name in the other clusters. Set the "
            f"cluster's {what} to {label} and give this cluster its value"
        )
    if len(has) > MAX_VALUES:
        return None  # more values than were read: one that is not among them may still exist
    asked = sorted(set(shown_values(row).values()) - set(has))
    if not asked or not has:
        return None
    return (
        f"No logs of the last 24 hours have {label} = {' or '.join(asked[:5])}, so reads for "
        f"that cluster find nothing. The values there: {listed}"
    )


def _plain(value: str) -> str:
    """A value the store gave, safe to show on one line."""
    return "".join(c if c.isprintable() else " " for c in value)[:80]


def _values(row: LogSource, label: str, now: datetime) -> list[str]:
    """Up to ``MAX_VALUES`` + 1 values of the cluster label in the last 24 hours (blocking)."""
    if row.kind == "loki":
        request = queries.loki_values_request(label, now - timedelta(hours=24), now)
        data = json.loads(_send(row, request)).get("data") or []
        return sorted(str(value) for value in data)[: MAX_VALUES + 1]
    fields = fields_of(row)
    for name in (label, f"{label}.keyword"):  # analysed text is counted under ".keyword"
        body = queries.values_body(name, fields.timestamp, MAX_VALUES + 1)
        try:
            answer = json.loads(_send(row, queries.search_request(_shape(row), body)))
        except RefusedError:
            continue
        buckets = (answer.get("aggregations") or {}).get("values", {}).get("buckets") or []
        if buckets:
            return [str(bucket["key"]) for bucket in buckets]
    return []


def _flat(document: object, prefix: str = "", depth: int = 0) -> list[str]:
    if not isinstance(document, dict) or depth > 4:
        return [prefix] if prefix else []
    names: list[str] = []
    for key, value in document.items():
        names.extend(_flat(value, f"{prefix}.{key}" if prefix else str(key), depth + 1))
    return names


async def test(row: LogSource) -> TestResult:
    unusable = problem(row)
    if unusable:
        return TestResult(ok=False, message=unusable)
    result = await asyncio.to_thread(_test, row)
    if not result.ok:
        logger.info("Log source {} failed its test: {}", row.name, result.message)
    return result


async def test_draft(session: AsyncSession, body: LogSourceIn, source_id: str | None) -> TestResult:
    """Test what is in the form, before saving. A saved secret is used only for its own host."""
    saved = await find(session, source_id) if source_id else None
    try:
        row = await _filled(body, saved)
    except LogSourceError as exc:
        return TestResult(ok=False, message=str(exc))
    return await test(row)


__all__ = ["HistoryLine", "LogSourceError", "SourceError"]
