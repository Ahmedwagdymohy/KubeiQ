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

``open_change_pull_request`` also keeps to one open pull request per workload and to
``MAX_AN_HOUR`` per asker, whoever calls it.
"""

import asyncio
import hashlib
import re
import secrets
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from pydantic import BaseModel
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository as audit
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.db.models import DEFAULT_ORG, FixPullRequest, GitConnection
from kubeiq.detectors.changes import Change, SetEnv, Target
from kubeiq.fixes import live, manifests, plan
from kubeiq.fixes.manifests import Edited, ManifestError
from kubeiq.fixes.models import PulledOut
from kubeiq.git import connections, repos
from kubeiq.git import text as hosted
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
# What is masked of one text before its first MAX_LINE characters are shown. Masking takes
# long on a very long text (its patterns look ahead), and nothing can stop it once it runs.
MAX_MASKED = 8192
RECHECK = timedelta(minutes=2)
MAX_SECONDS = 30.0  # to read the repository and write the change, before anything is opened
KEEP = timedelta(days=365)  # one that was merged or closed
MAX_AN_HOUR = 10  # pull requests one person, or KubeiQ itself, may open
_SHA = re.compile(r"[0-9a-f]{40}")
# A branch name that is safe in the path of a request to the host. Git allows more.
_BRANCH = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+=-]*(?:/[A-Za-z0-9_][A-Za-z0-9._+=-]*)*")
# Workloads whose pull request is being opened right now, in this process.
_opening: set[tuple[str, str, str, str]] = set()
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
    digest: str  # of the file, the title and the body: send it back to open exactly this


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
    line = " ".join(redact(str(text)[:MAX_MASKED]).split())
    return line[: MAX_LINE - 1] + "…" if len(line) > MAX_LINE else line


def _prose(text: object) -> str:
    """Text from a diagnosis, a cluster or a repository, for the body: masked and inert."""
    return hosted.quoted(redact(str(text)[:MAX_MASKED]), MAX_LINE)


def _code(text: object) -> str:
    return hosted.code(redact(str(text)[:MAX_MASKED]), MAX_LINE)


def _is_branch(name: str) -> bool:
    return (
        len(name) <= 255
        and bool(_BRANCH.fullmatch(name))
        and ".." not in name
        and not name.endswith((".", ".lock"))
        and ".lock/" not in name
    )


async def _app(registry: ClusterRegistry, request: Request) -> App:
    target = request.change.target
    try:
        api: ApiClient = registry.api_client(request.cluster_id)
        state = await gitops.state_of(request.cluster_id, api, org_id=request.org_id)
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
    if not _is_branch(follows):
        raise PullError(
            f"{app.name} follows a revision that is not a branch name KubeiQ can use. "
            "Make the change by hand"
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
    cut: bool  # the folder holds YAML files that are not in ``texts``
    unread: list[str]  # the ones known by name: too large, not readable, or past MAX_FILES


def _late(until: float) -> None:
    if time.monotonic() > until:
        raise PullError("Reading the repository took too long. Try again", status=504)


def _read(
    client: GitClient, repo: str, base: str, app: App, request: Request, until: float
) -> _Read:
    folder = (app.source.path or "").strip("/").removeprefix("./").strip("/")
    folder = "" if folder == "." else folder
    listed, cut = client.files(repo, base, folder)
    prefix = f"{folder}/" if folder else ""
    top = {prefix + name for name in ("Chart.yaml", *manifests.KUSTOMIZATIONS)}
    wanted = [f.path for f in listed if f.path in top]
    large = {f.path for f in listed if f.size is not None and f.size > MAX_FILE_BYTES}
    for path in manifests.order([f.path for f in listed], request.change.target):
        if path not in wanted:
            wanted.append(path)
    # A file that is not read may define the workload a second time: it is counted, not dropped.
    unread = [path for path in wanted if path in large]
    wanted = [path for path in wanted if path not in large]
    unread += wanted[MAX_FILES:]
    texts: dict[str, str] = {}
    versions: dict[str, str] = {}
    for path in wanted[:MAX_FILES]:
        _late(until)
        try:
            content = client.file(repo, base, path)
        except GitError:
            unread.append(path)  # too large for the host to send, or not text
            continue
        texts[path] = content.text
        versions[path] = content.sha
    return _Read(texts, versions, folder, cut or bool(unread), unread)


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


def _body(request: Request, app: App, edited: Edited, notes: list[str], tried: str) -> str:
    """The pull request's text. The host acts on what a body says (mentions, issue links, bot
    commands, HTML), and the diagnosis repeats logs: every value goes through ``_prose`` or
    ``_code``, and the diagnosis stands in a blockquote."""
    target = request.change.target
    tool = TOOL_NAMES[app.tool]
    lines = [
        f"> **{_prose(request.title)}**",
        ">",
        f"> {_prose(request.why)}",
        "",
        "### The change",
        f"{_prose(edited.what)}.",
        "",
        "### Why",
    ]
    shown = [_code(e) for e in request.evidence[:MAX_EVIDENCE] if str(e).strip()]
    lines += [f"- {e}" for e in shown] or ["- See the investigation in KubeiQ"]
    delivered = sorted({r.namespace for r in app.resources if r.namespace})
    lines += [
        "",
        "### What it affects",
        f"- {_prose(target.kind)} {_code(target.name)} in namespace {_code(target.namespace)}",
        f"- Delivered by the {tool} {app.kind} {_code(app.name)}"
        + (
            f", which delivers to {', '.join(_code(n) for n in delivered[:6])}" if delivered else ""
        ),
        f"- One file: {_code(edited.path)}. Every cluster that this folder is delivered to gets "
        "the change once it is merged",
    ]
    if notes:
        lines += ["", "### Check before merging"] + [f"- {_prose(n)}" for n in notes]
    who = (
        "KubeiQ opened this itself"
        if request.automatic
        else f"Asked for by {_prose(request.actor)}"
    )
    lines += [
        "",
        "---",
        f"{who}, from a diagnosis by KubeiQ. {_prose(tried)}. {tool} applies the change after "
        "the merge. KubeiQ does not merge it.",
    ]
    return "\n".join(lines)


def _prepare(
    row: GitConnection, repo: repos.Repo, app: App, request: Request, tried: str, until: float
) -> _Ready:
    """Runs in a thread, which nothing can stop from outside: it gives up by itself once
    ``until`` (``time.monotonic``) has passed."""
    client = connections.client(row)
    base = _base(client, repo.path, app)
    read = _read(client, repo.path, base, app, request, until)
    where = read.folder or "the repository root"
    if not read.texts:
        raise PullError(f"No YAML files were found under {where}")
    _late(until)
    try:
        edited = manifests.edit(read.texts, read.folder, request.change, request.value, until)
    except ManifestError as exc:
        more = " The folder holds more files than KubeiQ read." if read.cut else ""
        raise PullError(f"{exc}{more}") from exc
    target = request.change.target
    notes = list(edited.warnings)
    if read.cut:
        if edited.path.rsplit("/", 1)[-1] not in manifests.KUSTOMIZATIONS:
            names = ", ".join(read.unread[:3]) + (
                f" and {len(read.unread) - 3} more" if len(read.unread) > 3 else ""
            )
            raise PullError(
                f"KubeiQ did not read every file under {where}"
                + (f" ({names})" if names else "")
                + f", so {target.kind} {target.name} could be defined a second time there. "
                "Make the change by hand"
            )
        notes.append("The folder holds more files than KubeiQ read")
    tool = TOOL_NAMES[app.tool]
    # Also the commit's message: a host acts on both, and neither can be escaped.
    title = hosted.title(_one_line(f"Fix {target.name}: {edited.what.split(' in ')[0]}"))
    body = _body(request, app, edited, notes, tried)
    digest = hashlib.sha256(
        "\0".join((repo.host, repo.path, base, edited.path, edited.after, title, body)).encode()
    ).hexdigest()
    proposal = Proposal(
        repo=f"{repo.host}/{repo.path}",
        provider=row.provider,
        base=base,
        path=edited.path,
        summary=edited.what,
        diff=edited.diff,
        warnings=notes,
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
    cluster, namespace, org = request.cluster_id, request.change.target.namespace, request.org_id
    row = await connections.for_app(
        session, cluster, app, namespace=namespace, write=True, org_id=org
    )
    if row is None:
        reading = await connections.for_app(session, cluster, app, namespace=namespace, org_id=org)
        raise PullError(
            f"The connection {reading.name} may not open pull requests. An admin can allow it "
            "in Settings"
            if reading
            else f"No Git connection covers {repo.host}/{repo.path}. An admin can add one in "
            "Settings",
            status=403 if reading else 422,
        )
    tried = await _dry_run(session, registry, request)
    until = time.monotonic() + MAX_SECONDS
    try:
        # The thread checks ``until`` itself. Waiting a little longer than that only covers
        # one slow answer of the host, after which the thread ends too.
        return await asyncio.wait_for(
            asyncio.to_thread(_prepare, row, repo, app, request, tried, until), MAX_SECONDS + 10
        )
    except TimeoutError:
        raise PullError("Reading the repository took too long. Try again", status=504) from None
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


def _same_workload(request: Request) -> tuple[str, str, str, str]:
    target = request.change.target
    return request.org_id, request.cluster_id, target.namespace, f"{target.kind}/{target.name}"


async def _may_open(session: AsyncSession, request: Request) -> None:
    """One open pull request per workload, and ``MAX_AN_HOUR`` per asker. Raises ``PullError``."""
    org_id, cluster_id, namespace, target = _same_workload(request)
    result = await session.execute(
        select(FixPullRequest).where(
            FixPullRequest.org_id == org_id,
            FixPullRequest.cluster_id == cluster_id,
            FixPullRequest.namespace == namespace,
            FixPullRequest.target == target,
            FixPullRequest.state == "open",
        )
    )
    waiting = list(result.scalars())
    # Ask the host now: one that was merged or closed a moment ago must not stand in the way.
    await refresh(session, waiting, stale=timedelta(0))
    for row in waiting:
        if row.state == "open":
            word = "Merge request !" if row.provider == "gitlab" else "Pull request #"
            raise PullError(
                f"{word}{row.number} in {row.host}/{row.repo} already proposes a fix for "
                f"{request.change.target.name} and is still open. Merge or close it first",
                status=409,
            )
    # KubeiQ's own requests (``automatic``) are counted apart from the person's they name.
    asker = (
        FixPullRequest.user_id == request.user_id
        if request.user_id and not request.automatic
        else FixPullRequest.username == request.actor
    )
    recent = await session.scalar(
        select(func.count())
        .select_from(FixPullRequest)
        .where(
            FixPullRequest.org_id == org_id,
            FixPullRequest.automatic == request.automatic,
            asker,
            FixPullRequest.created_at >= datetime.now(UTC) - timedelta(hours=1),
        )
    )
    if (recent or 0) >= MAX_AN_HOUR:
        raise PullError(
            f"That was {MAX_AN_HOUR} pull requests in an hour. Wait before opening another",
            status=429,
        )


async def open_change_pull_request(
    session: AsyncSession,
    registry: ClusterRegistry,
    request: Request,
    expect: str | None = None,
) -> FixPullRequest:
    """Open one pull request with the change. ``expect`` is the ``digest`` of the proposal that
    was reviewed: when the repository moved since, nothing is opened (``PullError`` 409).

    Nothing is opened either while a pull request of KubeiQ's for the same workload is open
    (409), or when the asker opened ``MAX_AN_HOUR`` in the last hour (429). ``request.automatic``
    requests are counted under their own ``actor``.

    Every outcome is in the activity log. A branch that was pushed before a failure is named
    there, because KubeiQ does not delete branches.
    """
    key = _same_workload(request)
    if key in _opening:
        await _note(session, request, "Refused: one is being opened for this workload", ok=False)
        raise PullError("A pull request for this workload is being opened right now", 409)
    _opening.add(key)
    try:
        return await _open_one(session, registry, request, expect)
    finally:
        _opening.discard(key)


async def _open_one(
    session: AsyncSession, registry: ClusterRegistry, request: Request, expect: str | None
) -> FixPullRequest:
    try:
        await _may_open(session, request)
        ready = await _ready(session, registry, request)
    except PullError as exc:
        await _note(session, request, f"Refused: {exc}", ok=False)
        raise
    proposal = ready.proposal
    if expect is not None and expect != proposal.digest:
        await _note(session, request, "Refused: it changed after the review", ok=False)
        raise PullError("What would be opened changed since you reviewed it. Review it again", 409)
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
    # The table grows only here. The host keeps the request itself, and Activity that it was made.
    await session.execute(
        delete(FixPullRequest).where(
            FixPullRequest.org_id == row.org_id,
            FixPullRequest.state != "open",
            FixPullRequest.created_at < datetime.now(UTC) - KEEP,
        )
    )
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


async def refresh(
    session: AsyncSession, rows: list[FixPullRequest], stale: timedelta = RECHECK
) -> None:
    """Ask the host whether open pull requests were merged or closed. At most once every two
    minutes each (``stale``); a host that does not answer changes nothing."""
    now = datetime.now(UTC)
    changed = False
    for row in rows:
        checked = row.checked_at.replace(tzinfo=UTC) if row.checked_at else None
        if row.state != "open" or (checked and now - checked < stale):
            continue
        # Decided again each time: a connection that no longer lists the cluster, the
        # namespace or the repository is not used because it once opened the pull request.
        connection = await connections.for_opened(
            session,
            row.cluster_id,
            row.host,
            row.repo,
            namespace=row.namespace,
            org_id=row.org_id,
        )
        if connection is None:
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
