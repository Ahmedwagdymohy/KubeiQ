"""Proof under a root cause: the log line, the event, the field that led to it.

Detectors point at their evidence with refs (``Event/shop/web.17a``,
``Pod/shop/web-abc/app@previous#L12``). This turns the refs into what a person can read and
open, taken from the same evidence bundle the diagnosis was made from (already redacted).
"""

import re
from typing import Literal

from pydantic import BaseModel

from kubeiq.collectors.models import EvidenceBundle
from kubeiq.detectors.models import Finding

MAX_ITEMS = 8
MAX_TEXT = 400
_LOG = re.compile(
    r"^(?P<pod>Pod/[^/]+/[^/]+)/(?P<container>[^@#]+)(?P<previous>@previous)?#L(?P<line>\d+)$"
)
# Facts detectors keep in ``details`` that a person can check on the object.
_FACTS: dict[str, str] = {
    "scheduler_message": "What the scheduler says",
    "message": "What Kubernetes says",
    "log_line": "Log line",
    "registry": "What the registry says",
    "metric": "What the metrics say",
}


class EvidenceItem(BaseModel):
    kind: Literal["log", "event", "status", "spec"]
    ref: str  # the object to open, e.g. "Pod/shop/web-abc"
    title: str
    text: str
    container: str | None = None
    line: int | None = None  # 1-based line in the collected excerpt
    previous: bool = False  # from the container's previous run
    count: int | None = None  # how many times an event repeated


def _clip(text: str) -> str:
    text = text.strip()
    return text if len(text) <= MAX_TEXT else f"{text[: MAX_TEXT - 1].rstrip()}…"


def resolve(root: Finding, bundle: EvidenceBundle) -> list[EvidenceItem]:
    items: list[EvidenceItem] = []
    events = {e.ref: e for e in bundle.events}
    logs = {(lg.pod, lg.container, lg.previous): lg for lg in bundle.logs}
    here = {pod.ref for pod in bundle.pods}
    quoted = False
    for ref in root.evidence:
        if found := _LOG.match(ref):
            previous = bool(found["previous"])
            excerpt = logs.get((found["pod"], found["container"], previous))
            number = int(found["line"])
            if excerpt is None or not 0 < number <= len(excerpt.lines):
                continue
            run = " (previous run)" if previous else ""
            if previous and excerpt.origin:
                when = "before the last restart" if found["pod"] in here else "a pod that is gone"
                run = f" ({when}, from {excerpt.origin})"
            items.append(
                EvidenceItem(
                    kind="log",
                    ref=found["pod"],
                    title=f"Log of container {found['container']}{run}",
                    text=_clip(excerpt.lines[number - 1]),
                    container=found["container"],
                    line=number,
                    previous=previous,
                )
            )
            quoted = True
        elif event := events.get(ref):
            items.append(
                EvidenceItem(
                    kind="event",
                    ref=event.involved,
                    title=f"Event {event.reason}",
                    text=_clip(event.message),
                    count=event.count,
                )
            )
    for key, title in _FACTS.items():
        value = root.details.get(key)
        if not isinstance(value, str) or not value.strip():
            continue
        if key == "log_line" and quoted:
            continue
        if any(item.text == _clip(value) for item in items):
            continue  # the event already says it
        items.append(
            EvidenceItem(
                kind="log" if key == "log_line" else "status",
                ref=root.resource,
                title=title,
                text=_clip(value),
            )
        )
    if not items and root.cause and root.resource.split("/", 1)[0] != "Pod":
        # The proof is the object itself (a Service selector, an Ingress backend, a claim).
        items.append(
            EvidenceItem(kind="spec", ref=root.resource, title="On the object", text=root.summary)
        )
    # Logs first: they are the closest thing to the app saying why.
    order = {"log": 0, "status": 1, "spec": 2, "event": 3}
    return sorted(items, key=lambda i: order[i.kind])[:MAX_ITEMS]
