"""Commands for a release, and what to do when its last change did not finish.

KubeiQ does not run Helm: the person runs these. Each was tried with Helm 3 and Helm 4, except the
second ``helm uninstall``.
"""

import re
import shlex
from datetime import datetime, timedelta

from kubeiq.products.manager.helm.models import Advice, Command
from kubeiq.products.manager.helm.reading import Key, Record

# Helm waits 5 minutes by default. A change that is still pending after twice that was cut off.
STUCK_AFTER = timedelta(minutes=10)

_PLACEHOLDER = re.compile(r"<[a-z-]+>")


def helm(key: Key, storage: str | None, *words: str) -> str:
    namespace, _ = key
    quoted = [w if _PLACEHOLDER.fullmatch(w) else shlex.quote(w) for w in words]
    # Helm looks in Secrets unless told otherwise.
    driver = ["HELM_DRIVER=configmap"] if storage == "configmaps" else []
    return " ".join([*driver, "helm", *quoted, "-n", shlex.quote(namespace)])


def rollback(record: Record) -> str:
    return helm(record.key, record.storage, "rollback", record.key[1], str(record.revision))


def last_good(history: list[Record]) -> Record | None:
    """The newest revision that worked, before the last one. ``history``: newest first."""
    return next((r for r in history[1:] if r.status in ("deployed", "superseded")), None)


def commands(key: Key, history: list[Record]) -> list[Command]:
    """History, values and the way back, for the release's page."""
    storage = history[0].storage if history else None
    found = [
        Command(label="Revision history", command=helm(key, storage, "history", key[1])),
        Command(
            label="Values it was installed with",
            command=helm(key, storage, "get", "values", key[1]),
        ),
    ]
    good = last_good(history)
    if good:
        label = f"Roll back to revision {good.revision}"
        found.append(Command(label=label, command=rollback(good)))
    elif not history:  # the revisions are unknown: the history command lists them
        back = helm(key, storage, "rollback", key[1], "<revision>")
        found.append(Command(label="Roll back to an earlier revision", command=back))
    return found


def advise(history: list[Record], now: datetime) -> Advice | None:
    """What to say about the newest revision. ``history``: newest first, not empty."""
    last = history[0]
    good = last_good(history)
    look = helm(last.key, last.storage, "history", last.key[1])
    if last.status == "failed":
        if good:
            return Advice(
                tone="critical",
                title="The Last Change Failed",
                text=f"Revision {last.revision} failed and revision {good.revision} is the last "
                "one that worked. Helm does not undo a failed change, so parts of both may be "
                "running. Roll back, or fix the cause and upgrade again",
                commands=[look, rollback(good)],
            )
        return Advice(
            tone="critical",
            title="The Install Failed" if last.revision == 1 else "The Last Change Failed",
            text="There is no earlier revision that worked, so there is nothing to roll back to. "
            "Fix the cause, then install again over it with the same chart and values",
            commands=[
                look,
                helm(last.key, last.storage, "upgrade", "--install", last.key[1], "<chart>"),
            ],
        )
    if last.status == "uninstalling":
        if not _stuck(last, now):
            return _running("An uninstall")
        return Advice(
            tone="critical",
            title="The Uninstall Did Not Finish",
            text="Helm was stopped while it removed this release. Running it again deletes what is "
            "left of it",
            commands=[look, helm(last.key, last.storage, "uninstall", last.key[1])],
        )
    if not last.status.startswith("pending-"):
        return None
    change = last.status.removeprefix("pending-")
    if not _stuck(last, now):
        return _running(f"An {change}" if change[0] in "iu" else f"A {change}")
    blocked = (
        f"Helm was stopped during the {change} to revision {last.revision}. Until this is cleared "
        'it refuses every upgrade with "another operation is in progress". Make sure no Helm '
        "command or pipeline is still working on it, then roll back"
    )
    if good:
        text = f"{blocked} to revision {good.revision}, the last one that worked"
        way_out = rollback(good)
    else:
        text = f"{blocked} to the same revision, which runs the interrupted {change} again"
        way_out = rollback(last)
    title = f"The {change.capitalize()} Is Stuck"
    return Advice(tone="critical", title=title, text=text, commands=[look, way_out])


def _stuck(record: Record, now: datetime) -> bool:
    since = record.changed or record.created
    return since is None or now - since > STUCK_AFTER


def _running(what: str) -> Advice:
    minutes = int(STUCK_AFTER.total_seconds() // 60)
    return Advice(
        tone="info",
        title="In Progress",
        text=f"{what} started less than {minutes} minutes ago. After that KubeiQ calls it stuck",
    )
