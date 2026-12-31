"""Which delivery of a GitOps app a change to a cluster object was (ADR 0050)."""

from datetime import datetime, timedelta

from kubeiq.changes.models import Change, ChangeSource
from kubeiq.gitops.models import TOOL_NAMES, App, Delivery
from kubeiq.gitops.reading import commit_of

# A sync writes its objects between its start and its end. Without a start, it took this long
# at most.
LONGEST_SYNC = timedelta(minutes=10)
SLACK = timedelta(seconds=10)
# Tools that write for a GitOps app, as ``changes.cluster.tool`` names them.
_WRITERS = {"argocd": {"Argo CD"}, "flux": {"Flux", "Helm"}}
_DELIVERED = {"rollout", "config", "scale"}


def delivery_at(app: App, at: datetime) -> Delivery | None:
    """The delivery during which something written at ``at`` was written."""
    for delivery in app.history:
        start = delivery.started or delivery.at - LONGEST_SYNC
        if start - SLACK <= at <= delivery.at + SLACK:
            return delivery
    return None


def source(app: App, revision: str | None, exact: bool) -> ChangeSource:
    return ChangeSource(
        tool=TOOL_NAMES[app.tool],
        app=app.name,
        app_kind=app.kind,
        app_namespace=app.namespace,
        source_namespace=app.source.namespace,
        repo=app.source.repo,
        path=app.source.path,
        revision=revision,
        commit=commit_of(revision),
        exact=exact,
    )


def short(source: ChangeSource) -> str | None:
    """A revision as people say it: seven characters of a commit, or the chart version."""
    if source.commit:
        return source.commit[:7]
    return source.revision


def attach(app: App, changes: list[Change]) -> None:
    """Say for each change to this app's objects whether the app delivered it, and from which
    revision. ``changes`` are those of one incident, all on objects the app manages."""
    writers = _WRITERS[app.tool]
    latest: dict[str, datetime] = {}
    for change in changes:
        if change.kind in _DELIVERED:
            latest[change.ref] = max(change.at, latest.get(change.ref, change.at))
    for change in changes:
        if change.kind not in _DELIVERED or change.since is not None:
            continue
        if change.via and change.via not in writers:
            # kubectl, KubeiQ or another tool wrote to an object that Git describes.
            change.outside_git = change.kind != "scale"
            continue
        delivery = delivery_at(app, change.at)
        if delivery is not None:
            change.source = source(app, delivery.revision, exact=True)
        elif change.via and change.at == latest[change.ref]:
            change.source = source(app, app.revision, exact=False)
        found = change.source
        if found is None:
            continue
        name = short(found)
        what = "commit" if found.commit else "version"
        if found.exact and change.headline and name:
            change.headline += f", synced by {found.tool} from {what} {name}"
        if change.rollback:
            # The command works, and the tool puts the change back when it syncs on its own.
            where = f"Revert {what} {name}" if found.exact and name else "Make the change"
            change.rollback_note = (
                f"{found.tool} applies what Git says, so this lasts only until its next sync. "
                f"{where} in the repository to keep it"
            )
