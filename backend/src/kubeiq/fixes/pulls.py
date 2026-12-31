"""Fix as a pull request (ADR 0051): the fix of a workload that Git delivers, proposed where the
workload is defined.

Two functions are the whole surface, for the Doctor's button now and for automatic fixes later:

- ``prepare(session, registry, request)`` reads the repository and returns the exact change as a
  ``Proposal``. It writes nothing anywhere.
- ``open_change_pull_request(session, registry, request, expect=...)`` makes one branch, one
  commit and one pull request, records it and writes the activity log.

Neither decides who may ask: the caller checks access first (``fix`` on the workload's namespace).
Both refuse unless an admin allowed pull requests on the connection that covers the repository.
Nothing here merges, pushes to an existing branch, or changes the cluster.
"""

import asyncio
import hashlib
import re
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from pydantic import BaseModel
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository as audit
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.db.models import DEFAULT_ORG, FixPullRequest, GitConnection
from kubeiq.detectors.changes import Change, SetEnv, Target
from kubeiq.fixes import live, manifests, plan
from kubeiq.fixes.manifests import Edited, ManifestError
from kubeiq.fixes.models import PulledOut
from kubeiq.git import connections, repos
from kubeiq.git.client import GitClient
from kubeiq.git.models import FileEdit, GitError, NotFoundError, PullRequest
from kubeiq.gitops import service as gitops
from kubeiq.gitops.models import TOOL_NAMES, App
from kubeiq.security.redaction import redact
from kubeiq.settings.service import changes_enabled

ACTION = "git.pull_request"
MAX_FILES = 40  # read from the repository for one fix
MAX_FILE_BYTES = 512 * 1024
MAX_EVIDENCE = 6
MAX_LINE = 300
RECHECK = timedelta(minutes=2)
_SHA = re.compile(r"[0-9a-f]{40}")
_BRANCH_PART = re.compile(r"[^a-z0-9-]+")


class PullError(Exception):
    """The pull request cannot be made. The text is for the person who asked.
    ``status``: 409 when what they reviewed is no longer what would be opened."""

    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class Request:
    """One fix to propose. ``title``, ``why`` and ``evidence`` go into the pull request's text,
    masked first; ``actor`` is who asked, named there and in the activity log."""

    cluster_id: str
    change: Change
    value: str | None  # the answer to ``fixes.plan.ask``, when the change asks
    title: str
    why: str
    actor: str
    evidence: list[str] = field(default_factory=list)
    user_id: str | None = None
    investigation_id: str | None = None
    incident_id: str | None = None
    automatic: bool = False  # opened by KubeiQ itself, not by a person's click
    org_id: str = DEFAULT_ORG


class Proposal(BaseModel):
    """What would be opened, to review first."""

    repo: str  # "github.com/acme/deploy"
    provider: str
    base: str  # the branch the pull request goes to
    path: str
    summary: str
    diff: str
    warnings: list[str]
    title: str
    body: str
    app: str  # "Argo CD app shop-web"
    digest: str  # send it back to open exactly this


def to_out(row: FixPullRequest) -> PulledOut:
    return PulledOut(
        id=row.id,
        incident_id=row.incident_id,
        provider=row.provider,
        repo=f"{row.host}/{row.repo}",
        number=row.number,
        url=row.url,
        title=row.title,
        summary=row.summary,
        username=row.username,
        state=row.state,
        created_at=row.created_at,
        merged_at=row.merged_at,
    )


@dataclass
class _Ready:
    proposal: Proposal
    row: GitConnection
    client: GitClient
    repo: repos.Repo
    edited: Edited
    replaces: str  # the version of the file that was read
    app: App


def _one_line(text: str) -> str:
    line = " ".join(redact(str(text)).split())
    return line[: MAX_LINE - 1] + "…" if len(line) > MAX_LINE else line


async def _app(registry: ClusterRegistry, request: Request) -> App:
    target = request.change.target
    try:
        api: ApiClient = registry.api_client(request.cluster_id)
        state = await gitops.state_of(request.cluster_id, api)
    except Exception as exc:
        raise PullError("The cluster could not be read", status=502) from exc
    app = gitops.delivering(state, target.kind, target.namespace, target.name)
    if app is None:
        raise PullError(
            f"No Argo CD or Flux app delivers {target.kind} {target.name}, "
            "so there is no repository to change"
        )
    return app


def _base(client: GitClient, repo: str, app: App) -> str:
    """The branch the change belongs on: the one the app follows."""
    default, may_push = client.default_branch(repo)
    if not may_push:
        raise PullError("The connection's token may not push a branch to this repository")
    follows = (app.source.target or "").strip()
    if follows in ("", "HEAD") or follows == default:
        return default
    follows = follows.removeprefix("refs/heads/")
    if _SHA.fullmatch(follows) or follows.startswith("refs/"):
        raise PullError(
            f"{app.name} is pinned to {follows[:12]}, not to a branch. "
            "KubeiQ cannot tell where the change belongs"
        )
    try:
        client.head(repo, follows)
    except NotFoundError:
        raise PullError(
            f"{app.name} follows {follows}, which is not a branch. "
            "KubeiQ cannot tell where the change belongs"
        ) from None
    return follows


@dataclass
class _Read:
    texts: dict[str, str]
    versions: dict[str, str]
    folder: str
    cut: bool


def _read(client: GitClient, repo: str, base: str, app: App, request: Request) -> _Read:
    folder = (app.source.path or "").strip("/").removeprefix("./").strip("/")
    folder = "" if folder == "." else folder
    listed, cut = client.files(repo, base, folder)
    prefix = f"{folder}/" if folder else ""
    top = {prefix + name for name in ("Chart.yaml", *manifests.KUSTOMIZATIONS)}
    wanted = [f.path for f in listed if f.path in top]
    small = [f.path for f in listed if f.size is None or f.size <= MAX_FILE_BYTES]
    for path in manifests.order(small, request.change.target):
        if path not in wanted:
            wanted.append(path)
    texts: dict[str, str] = {}
    versions: dict[str, str] = {}
    for path in wanted[:MAX_FILES]:
        try:
            content = client.file(repo, base, path)
        except GitError:
            continue  # too large or not text: not a manifest KubeiQ would edit
        texts[path] = content.text
        versions[path] = content.sha
    return _Read(texts, versions, folder, cut or len(wanted) > MAX_FILES)


async def _dry_run(session: AsyncSession, registry: ClusterRegistry, request: Request) -> str:
    """Have the API server try the same change on the live object, when KubeiQ may. One line for
    the pull request. Changes nothing and never raises."""
    if not await changes_enabled(session):
        return "Not tried on the cluster: cluster changes are turned off in KubeiQ"
    try:
        api = registry.api_client(request.cluster_id)
        path = plan.path_of(request.change.target)
        now = await asyncio.to_thread(live.get, api, path)
        planned = plan.plan(request.change, now, request.value)
        ops, _ = plan.patch(now, planned.edits)
        result = await asyncio.to_thread(live.send, api, path, ops, dry_run=True)
    except ApiException as exc:
        if exc.status == 403:
            return "Not tried on the cluster: KubeiQ has read-only access to it"
        return f"The cluster refused the same change in a dry run ({exc.status}). Check it"
    except plan.PlanError as exc:
        return f"Not tried on the cluster: {_one_line(str(exc))}"
    except Exception:
        return "Not tried on the cluster: it could not be reached"
    if not plan.holds(result, planned.edits, "after"):
        return "In a dry run the cluster did not keep this change: a policy in it sets the field"
    return "The cluster accepted the same change in a server-side dry run. Nothing was changed"


def _body(request: Request, app: App, edited: Edited, cut: bool, tried: str) -> str:
    target = request.change.target
    tool = TOOL_NAMES[app.tool]
    lines = [
        f"**{_one_line(request.title)}**",
        "",
        _one_line(request.why),
        "",
        "### The change",
        f"{edited.what}.",
        "",
        "### Why",
    ]
    shown = [_one_line(e) for e in request.evidence[:MAX_EVIDENCE] if str(e).strip()]
    lines += [f"- {e}" for e in shown] or ["- See the investigation in KubeiQ"]
    delivered = sorted({r.namespace for r in app.resources if r.namespace})
    lines += [
        "",
        "### What it affects",
        f"- {target.kind} `{target.name}` in namespace `{target.namespace}`",
        f"- Delivered by the {tool} {app.kind} `{app.name}`"
        + (
            f", which delivers to {', '.join(f'`{n}`' for n in delivered[:6])}" if delivered else ""
        ),
        f"- One file: `{edited.path}`. Every cluster that this folder is delivered to gets the "
        "change once it is merged",
    ]
    notes = list(edited.warnings)
    if cut:
        notes.append("The folder holds more files than KubeiQ read")
    if notes:
        lines += ["", "### Check before merging"] + [f"- {n}" for n in notes]
    who = "KubeiQ opened this itself" if request.automatic else f"Asked for by {request.actor}"
    lines += [
        "",
        "---",
        f"{who}, from a diagnosis by KubeiQ. {tried}. {tool} applies the change after the merge. "
        "KubeiQ does not merge it.",
    ]
    return "\n".join(lines)


def _prepare(
    row: GitConnection, repo: repos.Repo, app: App, request: Request, tried: str
) -> _Ready:
    client = connections.client(row)
    base = _base(client, repo.path, app)
    read = _read(client, repo.path, base, app, request)
    if not read.texts:
        raise PullError(f"No YAML files were found under {read.folder or 'the repository root'}")
    try:
        edited = manifests.edit(read.texts, read.folder, request.change, request.value)
    except ManifestError as exc:
        more = " The folder holds more files than KubeiQ read." if read.cut else ""
        raise PullError(f"{exc}{more}") from exc
    tool = TOOL_NAMES[app.tool]
    title = _one_line(f"Fix {request.change.target.name}: {edited.what.split(' in ')[0]}")[:120]
    body = _body(request, app, edited, read.cut, tried)
    digest = hashlib.sha256(
        "\0".join((repo.host, repo.path, base, edited.path, edited.after)).encode()
    ).hexdigest()
    proposal = Proposal(
        repo=f"{repo.host}/{repo.path}",
        provider=row.provider,
        base=base,
        path=edited.path,
        summary=edited.what,
        diff=edited.diff,
        warnings=edited.warnings,
        title=title,
        body=body,
        app=f"{tool} {'app' if app.kind == 'Application' else app.kind} {app.name}",
        digest=digest,
    )
    return _Ready(proposal, row, client, repo, edited, read.versions[edited.path], app)


async def _ready(session: AsyncSession, registry: ClusterRegistry, request: Request) -> _Ready:
    if isinstance(request.change, SetEnv):
        raise PullError(
            "Git would hold this value as plain text for everyone who can read the repository. "
            "Add it there by hand, from a Secret"
        )
    app = await _app(registry, request)
    if app.source.kind != "git" or not app.source.repo:
        raise PullError(
            f"{app.name} is not delivered from a Git repository, so there is no file to change"
        )
    repo = repos.parse(app.source.repo)
    if repo is None:
        raise PullError("The address of the app's repository is not one KubeiQ can open")
    cluster, namespace = request.cluster_id, request.change.target.namespace
    row = await connections.for_app(session, cluster, app, namespace=namespace, write=True)
    if row is None:
        reading = await connections.for_app(session, cluster, app, namespace=namespace)
        raise PullError(
            f"The connection {reading.name} may not open pull requests. An admin can allow it "
            "in Settings"
            if reading
            else f"No Git connection covers {repo.host}/{repo.path}. An admin can add one in "
            "Settings",
            status=403 if reading else 422,
        )
    tried = await _dry_run(session, registry, request)
    try:
        return await asyncio.to_thread(_prepare, row, repo, app, request, tried)
    except GitError as exc:
        raise PullError(str(exc), status=502) from exc


async def prepare(session: AsyncSession, registry: ClusterRegistry, request: Request) -> Proposal:
    """The exact change as it would be proposed. Reads the repository; writes nothing."""
    return (await _ready(session, registry, request)).proposal


def _branch(request: Request) -> str:
    name = _BRANCH_PART.sub("-", request.change.target.name.lower()).strip("-")[:40] or "workload"
    return f"kubeiq/fix-{name}-{secrets.token_hex(4)}"


def _open(ready: _Ready, branch: str) -> PullRequest:
    client, repo, proposal = ready.client, ready.repo.path, ready.proposal
    client.create_branch(repo, branch, client.head(repo, proposal.base))
    client.commit_files(
        repo,
        branch,
        proposal.title,
        [FileEdit(path=ready.edited.path, text=ready.edited.after, replaces=ready.replaces)],
    )
    return client.open_pull(repo, branch, proposal.base, proposal.title, proposal.body)


async def _note(session: AsyncSession, request: Request, detail: str, ok: bool) -> None:
    target = request.change.target
    await audit.record(
        session,
        request.actor,
        ACTION,
        target=f"{target.kind}/{target.name}",
        cluster_id=request.cluster_id,
        namespace=target.namespace,
        detail=detail,
        ok=ok,
    )


async def open_change_pull_request(
    session: AsyncSession,
    registry: ClusterRegistry,
    request: Request,
    expect: str | None = None,
) -> FixPullRequest:
    """Open one pull request with the change. ``expect`` is the ``digest`` of the proposal that
    was reviewed: when the repository moved since, nothing is opened (``PullError`` 409).

    Every outcome is in the activity log. A branch that was pushed before a failure is named
    there, because KubeiQ does not delete branches.
    """
    try:
        ready = await _ready(session, registry, request)
    except PullError as exc:
        await _note(session, request, f"Refused: {exc}", ok=False)
        raise
    proposal = ready.proposal
    if expect is not None and expect != proposal.digest:
        await _note(session, request, "Refused: the repository changed after the review", ok=False)
        raise PullError("The repository changed since you reviewed this. Review it again", 409)
    branch = _branch(request)
    try:
        pull = await asyncio.to_thread(_open, ready, branch)
    except GitError as exc:
        await _note(
            session,
            request,
            f"Failed in {proposal.repo}: {exc}. The branch {branch} may exist there",
            ok=False,
        )
        raise PullError(str(exc), status=502) from exc
    row = FixPullRequest(
        org_id=request.org_id,
        investigation_id=request.investigation_id,
        incident_id=request.incident_id,
        cluster_id=request.cluster_id,
        namespace=request.change.target.namespace,
        target=f"{request.change.target.kind}/{request.change.target.name}",
        connection_id=ready.row.id,
        provider=ready.row.provider,
        host=ready.repo.host,
        repo=ready.repo.path,
        number=pull.number,
        url=pull.url,
        branch=branch,
        base=proposal.base,
        path=proposal.path,
        title=proposal.title,
        summary=proposal.summary,
        user_id=request.user_id,
        username=request.actor,
        automatic=request.automatic,
        state="open",
    )
    session.add(row)
    await _note(
        session,
        request,
        f"Opened {'merge' if row.provider == 'gitlab' else 'pull'} request {pull.number} in "
        f"{proposal.repo}: {proposal.summary}",
        ok=True,
    )
    await session.commit()
    return row


async def of_incident(
    session: AsyncSession,
    investigation_id: str,
    incident_id: str,
    cluster_id: str,
    target: Target | None,
    org_id: str = DEFAULT_ORG,
) -> list[FixPullRequest]:
    """The pull requests opened from this incident, and any still open for the same workload:
    a later scan of the same problem shows the one that waits, and does not offer a second."""
    same = and_(
        FixPullRequest.investigation_id == investigation_id,
        FixPullRequest.incident_id == incident_id,
    )
    if target is not None:
        same = or_(
            same,
            and_(
                FixPullRequest.cluster_id == cluster_id,
                FixPullRequest.namespace == target.namespace,
                FixPullRequest.target == f"{target.kind}/{target.name}",
                FixPullRequest.state == "open",
            ),
        )
    result = await session.execute(
        select(FixPullRequest)
        .where(FixPullRequest.org_id == org_id, same)
        .order_by(FixPullRequest.created_at.desc())
        .limit(10)
    )
    return list(result.scalars())


async def refresh(session: AsyncSession, rows: list[FixPullRequest]) -> None:
    """Ask the host whether open pull requests were merged or closed. At most once every two
    minutes each; a host that does not answer changes nothing."""
    now = datetime.now(UTC)
    changed = False
    for row in rows:
        checked = row.checked_at.replace(tzinfo=UTC) if row.checked_at else None
        if row.state != "open" or (checked and now - checked < RECHECK):
            continue
        connection = (
            await connections.find(session, row.connection_id) if row.connection_id else None
        )
        if connection is None or connection.host != row.host:
            continue
        try:
            client = connections.client(connection)
            pull = await asyncio.to_thread(client.pull, row.repo, row.number)
        except GitError:
            continue
        row.state, row.merged_at, row.checked_at = pull.state, pull.merged_at, now
        changed = True
    if changed:
        await session.commit()


class Totals(BaseModel):
    opened: int = 0
    merged: int = 0
    closed: int = 0
    open: int = 0


async def totals(session: AsyncSession, org_id: str = DEFAULT_ORG) -> Totals:
    result = await session.execute(
        select(FixPullRequest.state).where(FixPullRequest.org_id == org_id)
    )
    states = [s for (s,) in result.all()]
    return Totals(
        opened=len(states),
        merged=states.count("merged"),
        closed=states.count("closed"),
        open=states.count("open"),
    )
