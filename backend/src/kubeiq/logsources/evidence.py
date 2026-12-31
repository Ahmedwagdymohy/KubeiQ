"""Earlier logs for a diagnosis, from the log source that covers the cluster (ADR 0056).

The kubelet keeps one previous run of a container, and nothing of a pod that is gone. When a
container restarted and that run is no longer on the node, or a Job failed and its pods were
removed, the lines from before are read from the log store, with the same redaction and caps as
live logs (``collectors.logs.condense``). With no source nothing happens.
"""

import asyncio
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from loguru import logger

from kubeiq.collectors import logs
from kubeiq.collectors.models import EvidenceBundle, LogExcerpt
from kubeiq.db.models import LogSource
from kubeiq.db.session import get_sessionmaker
from kubeiq.logsources import service
from kubeiq.logsources.http import SourceError
from kubeiq.logsources.models import KIND_NAMES, History, HistoryQuery

MAX_READS = 6  # per scan
SCAN_SECONDS = 12.0  # for all of them together
WINDOW = timedelta(hours=1)  # before a restart
JOB_WINDOW = timedelta(hours=6)  # before the scan, for a Job whose pods are gone
# The pods a Job makes: its name, an index for indexed Jobs, and five random characters.
_JOB_POD = r"(?:-\d+)?-[a-z0-9]{5}"


@dataclass(frozen=True)
class Wanted:
    """One read: a container that restarted, or the pods of a Job that are gone."""

    query: HistoryQuery
    pod: str | None  # the pod's ref, when it still exists
    job: str | None = None  # the Job's name


@dataclass(frozen=True)
class Outcome:
    read: int  # excerpts added
    source: str | None  # "Loki 'prod'", when something was asked
    error: str | None = None


def wanted(bundle: EvidenceBundle) -> list[Wanted]:
    """What the node can no longer give and the diagnosis would use."""
    found: list[Wanted] = []
    have = {(lg.pod, lg.container): lg for lg in bundle.logs if lg.previous}
    for pod in bundle.unhealthy_pods[: logs.MAX_PODS]:
        for container in pod.containers:
            if container.restart_count == 0:
                continue
            excerpt = have.get((pod.ref, container.name))
            if excerpt is not None and excerpt.lines and not excerpt.error:
                continue  # the node still has the run before
            end = container.started_at or container.last_finished_at or bundle.collected_at
            query = _query(pod.namespace, pod.name, container.name, end - WINDOW, end)
            if query is not None:
                found.append(Wanted(query, pod.ref))
    owners = {pod.owner for pod in bundle.pods if pod.owner}
    for job in bundle.jobs:
        if not job.failed_reason or job.ref in owners or f"Job/{job.name}" in owners:
            continue
        end = bundle.collected_at
        query = _query(job.namespace, job.name, None, end - JOB_WINDOW, end, generated=True)
        if query is not None:
            found.append(Wanted(query, None, job.name))
    return found[:MAX_READS]


def _query(
    namespace: str,
    pod: str,
    container: str | None,
    start: datetime,
    end: datetime,
    generated: bool = False,
) -> HistoryQuery | None:
    try:
        return HistoryQuery(
            namespace=namespace,
            pod=pod,
            prefix=generated,
            container=container,
            start=start,
            end=end,
            limit=logs.TAIL_LINES,
        )
    except ValueError:
        return None  # a name the store is never asked about


def excerpts(want: Wanted, history: History, origin: str) -> list[LogExcerpt]:
    """What was read, as excerpts of a previous run. For a Job: its newest pod, per container."""
    lines = history.lines
    if want.job is not None:
        shape = re.compile(re.escape(want.job) + _JOB_POD)
        lines = [line for line in lines if shape.fullmatch(line.pod)]
        if lines:
            newest = lines[-1].pod
            lines = [line for line in lines if line.pod == newest]
    by_container: dict[tuple[str, str], list[str]] = {}
    for line in lines:
        by_container.setdefault((line.pod, line.container), []).append(line.text)
    found = []
    for (pod, container), text in by_container.items():
        ref = want.pod or f"Pod/{want.query.namespace}/{pod}"
        name = container or want.query.container or "app"
        kept, truncated = logs.condense(text)
        found.append(
            LogExcerpt(
                ref=f"{ref}/{name}",
                pod=ref,
                container=name,
                previous=True,
                lines=kept,
                truncated=truncated or history.truncated,
                origin=origin,
            )
        )
    return found


async def _source(cluster_id: str) -> LogSource | None:
    async with get_sessionmaker()() as session:
        return await service.covering(session, cluster_id)


async def add_earlier_logs(bundle: EvidenceBundle) -> Outcome | None:
    """Put earlier logs into ``bundle.logs``. None when there is nothing to ask or nobody to
    ask; never raises: a log store that is down must not stop a diagnosis."""
    asks = wanted(bundle)
    if not asks:
        return None
    try:
        source = await _source(bundle.scope.cluster_id)
    except Exception as exc:
        logger.warning("Looking up the log source failed: {}", exc)
        return None
    if source is None:
        return None
    origin = f"{KIND_NAMES[source.kind]} '{source.name}'"

    async def one(want: Wanted) -> list[LogExcerpt] | str:
        try:
            history = await service.history(source, want.query, bundle.scope.cluster_id)
            return excerpts(want, history, origin)
        except SourceError as exc:
            return str(exc)
        except Exception as exc:
            logger.warning("Reading earlier logs from {} failed: {}", origin, exc)
            return "It gave an answer that could not be read"

    try:
        results = await asyncio.wait_for(
            asyncio.gather(*(one(want) for want in asks)), SCAN_SECONDS
        )
    except TimeoutError:
        return Outcome(0, origin, "It took too long to answer")
    added = 0
    error = None
    for result in results:
        if isinstance(result, str):
            error = error or result
            continue
        for excerpt in result:
            if not excerpt.lines:
                continue
            # In place of the previous run the node could not give.
            bundle.logs = [
                lg
                for lg in bundle.logs
                if not (lg.previous and lg.pod == excerpt.pod and lg.container == excerpt.container)
            ]
            bundle.logs.append(excerpt)
            added += 1
    return Outcome(added, origin, error)
