"""Git connections an admin saves in Settings (ADR 0051).

The token is encrypted with the settings key and is write-only: no answer, log line or audit
record holds it. A connection is for one host, for the organisations, groups or repositories it
lists, and for the clusters it lists.

``for_app`` (with ``for_source`` and ``for_owner``, the same rule for what was recorded of an
app) is the one place that decides whether something in a cluster may use a connection. Whoever
may write a GitOps object decides which repository it names, so nothing else may pick a
connection from a repository's address alone. ``for_opened`` is the same rule for a pull request
KubeiQ opened itself, whose repository was decided then.
"""

import asyncio
import re
from datetime import datetime

from pydantic import BaseModel, Field, SecretStr, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.changes.models import ChangeSource
from kubeiq.db.models import DEFAULT_ORG, GitConnection
from kubeiq.git import http, repos
from kubeiq.git.client import GitClient, api_address, client_for
from kubeiq.git.models import GitError, Identity, ProviderName
from kubeiq.git.repos import Repo
from kubeiq.gitops import trust
from kubeiq.gitops.models import App, Owner
from kubeiq.investigations.models import UtcDatetime
from kubeiq.settings.crypto import SecretError, decrypt, encrypt

MAX_CONNECTIONS = 20
MAX_OWNERS = 50
MAX_CLUSTERS = 200
MAX_NAMESPACES = 50
DEFAULT_HOSTS: dict[str, str] = {"github": "github.com", "gitlab": "gitlab.com"}
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,62}[A-Za-z0-9]|[A-Za-z0-9]")
_HOST = re.compile(
    r"(?=.{4,253}\Z)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+"
)
_OWNER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,99}(/[A-Za-z0-9_][A-Za-z0-9._-]{0,99}){0,7}")
_NAMESPACE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")


class InvalidConnectionError(ValueError):
    """What was entered cannot be saved; the message is for the admin."""


class ConnectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    provider: ProviderName
    # Empty: github.com or gitlab.com. Otherwise the company's own server, without a path.
    host: str = Field(default="", max_length=300)
    # None keeps the saved one, when the connection is already there.
    token: SecretStr | None = Field(default=None, min_length=8, max_length=4096)
    # Organisations, groups or repositories this token is for.
    owners: list[str] = Field(default_factory=list, max_length=MAX_OWNERS)
    # The other choice: every repository the token can see on the host. Reading only.
    all_repositories: bool = False
    # The clusters whose GitOps apps may use it. Empty: none, so it is not used.
    clusters: list[str] = Field(default_factory=list, max_length=MAX_CLUSTERS)
    # Only for workloads in these namespaces of those clusters. Empty: all of them.
    namespaces: list[str] = Field(default_factory=list, max_length=MAX_NAMESPACES)
    pull_requests: bool = False

    @field_validator("owners")
    @classmethod
    def _clean(cls, value: list[str]) -> list[str]:
        cleaned = sorted({v.strip().strip("/") for v in value if v.strip()})
        for owner in cleaned:
            if not _OWNER.fullmatch(owner) or ".." in owner:
                raise ValueError(f"{owner!r} is not an organisation, group or repository")
        return cleaned

    @field_validator("clusters")
    @classmethod
    def _clusters(cls, value: list[str]) -> list[str]:
        cleaned = sorted({v.strip() for v in value if v.strip()})
        if any(len(c) > 512 for c in cleaned):
            raise ValueError("That is not a cluster")
        return cleaned

    @field_validator("namespaces")
    @classmethod
    def _namespaces(cls, value: list[str]) -> list[str]:
        cleaned = sorted({v.strip() for v in value if v.strip()})
        for namespace in cleaned:
            if not _NAMESPACE.fullmatch(namespace):
                raise ValueError(f"{namespace!r} is not a namespace")
        return cleaned


class ConnectionOut(BaseModel):
    id: str
    name: str
    provider: ProviderName
    host: str
    token_set: bool = True
    token_hint: str
    owners: list[str]
    all_repositories: bool
    clusters: list[str]
    namespaces: list[str]
    pull_requests: bool
    login: str | None
    created_by: str
    updated_at: UtcDatetime


class TestResult(BaseModel):
    __test__ = False  # not a test class

    ok: bool
    message: str
    login: str | None = None


def clean_host(provider: ProviderName, raw: str) -> str:
    host = raw.strip().lower().removeprefix("https://").strip("/")
    if not host:
        return DEFAULT_HOSTS[provider]
    if not _HOST.fullmatch(host):
        raise InvalidConnectionError(
            "Enter only the server's host name, such as github.example.com, without a path"
        )
    return host


def view(row: GitConnection) -> ConnectionOut:
    return ConnectionOut(
        id=row.id,
        name=row.name,
        provider=row.provider,
        host=row.host,
        token_hint=row.token_hint,
        owners=list(row.owners or []),
        all_repositories=bool(row.all_repositories),
        clusters=list(row.clusters or []),
        namespaces=list(row.namespaces or []),
        pull_requests=row.pull_requests,
        login=row.login,
        created_by=row.created_by,
        updated_at=row.updated_at,
    )


async def rows(session: AsyncSession, org_id: str = DEFAULT_ORG) -> list[GitConnection]:
    query = select(GitConnection).where(GitConnection.org_id == org_id)
    return list((await session.execute(query.order_by(GitConnection.name))).scalars())


async def find(
    session: AsyncSession, connection_id: str, org_id: str = DEFAULT_ORG
) -> GitConnection | None:
    query = select(GitConnection).where(
        GitConnection.org_id == org_id, GitConnection.id == connection_id
    )
    return (await session.execute(query)).scalar_one_or_none()


async def save(
    session: AsyncSession,
    body: ConnectionIn,
    by: str,
    now: datetime,
    connection_id: str | None,
    org_id: str = DEFAULT_ORG,
) -> tuple[GitConnection, bool]:
    """Add a connection, or change the one with this id. True when it is new."""
    name = " ".join(body.name.split())
    if not _NAME.fullmatch(name):
        raise InvalidConnectionError(
            "Use letters, digits, spaces, dots, dashes and underscores in the name"
        )
    host = clean_host(body.provider, body.host)
    if body.all_repositories and body.owners:
        raise InvalidConnectionError(
            "Either list the organisations and repositories, or choose all repositories"
        )
    if not body.all_repositories and not body.owners:
        raise InvalidConnectionError(
            "List the organisations, groups or repositories this connection is for"
        )
    deepest = repos.DEPTH.get(body.provider)
    if deepest and any(owner.count("/") >= deepest for owner in body.owners):
        raise InvalidConnectionError(
            "On GitHub, list an organisation (acme) or one repository (acme/deploy)"
        )
    if body.all_repositories and body.pull_requests:
        raise InvalidConnectionError(
            "A connection for all repositories only reads. To open pull requests, list the "
            "organisations or repositories"
        )
    row = await find(session, connection_id, org_id) if connection_id else None
    if connection_id and row is None:
        raise InvalidConnectionError("There is no such connection")
    created = row is None
    if row is None:
        if body.token is None:
            raise InvalidConnectionError("Enter the access token")
        count = (
            select(func.count()).select_from(GitConnection).where(GitConnection.org_id == org_id)
        )
        if ((await session.execute(count)).scalar() or 0) >= MAX_CONNECTIONS:
            raise InvalidConnectionError(
                f"There are {MAX_CONNECTIONS} connections, the most allowed"
            )
        row = GitConnection(
            org_id=org_id, name=name, provider=body.provider, host=host, token="", created_by=by
        )
        session.add(row)
    elif body.token is None and (host != row.host or body.provider != row.provider):
        # A saved token is never sent to another host than the one it was entered for.
        raise InvalidConnectionError("Enter the access token for the new host")
    row.name, row.provider, row.host = name, body.provider, host
    row.owners = body.owners
    row.all_repositories = body.all_repositories
    row.clusters, row.namespaces = body.clusters, body.namespaces
    row.pull_requests = body.pull_requests
    if body.token is not None:
        value = body.token.get_secret_value().strip()
        row.token = encrypt(value)
        row.token_hint = value[-4:]
        row.login = None
    row.updated_at = now
    await session.commit()
    return row, created


async def remove(
    session: AsyncSession, connection_id: str, org_id: str = DEFAULT_ORG
) -> GitConnection | None:
    row = await find(session, connection_id, org_id)
    if row is None:
        return None
    await session.delete(row)
    await session.commit()
    return row


def client(row: GitConnection) -> GitClient:
    """Raises ``GitError`` when the saved token can no longer be read."""
    try:
        token = decrypt(row.token)
    except SecretError as exc:
        raise GitError(
            f"The token of {row.name} can no longer be read. Save it again in Settings"
        ) from exc
    return client_for(row.provider, row.host, token)  # type: ignore[arg-type]


def covers(row: GitConnection, repo: Repo) -> int:
    """How closely a connection fits a repository: 0 when it is not for it, 1 when it is only
    for it as one of "all repositories", more for a listed owner or repository (the narrower,
    the more)."""
    if row.host != repo.host or not repos.valid_path(repo.path, row.provider):
        return 0
    path = repo.path.lower()
    fits = [
        o for o in (x.lower() for x in row.owners or []) if path == o or path.startswith(o + "/")
    ]
    if fits:
        return 1 + max(len(o) for o in fits)
    return 1 if row.all_repositories and not row.owners else 0


def serves(row: GitConnection, cluster_id: str, namespace: str | None) -> bool:
    """Whether a connection is for this cluster, and for this namespace when it lists any. A
    connection that lists no cluster is for none."""
    if cluster_id not in (row.clusters or []):
        return False
    listed = row.namespaces or []
    return not listed or (namespace is not None and namespace in listed)


async def _choose(
    session: AsyncSession,
    cluster_id: str,
    placed: tuple[str | None, ...],
    repo_url: str | None,
    namespace: str | None,
    write: bool,
    org_id: str,
) -> GitConnection | None:
    """``placed``: the namespace of the app, and of its source object when it has one."""
    repo = repos.parse(repo_url)
    if repo is None or not placed or placed[0] is None:
        return None
    trusted = await trust.namespaces(session, cluster_id, org_id)
    if any(p not in trusted for p in placed if p is not None):
        return None
    return await _closest(session, cluster_id, repo, namespace, write, org_id)


async def _closest(
    session: AsyncSession,
    cluster_id: str,
    repo: Repo,
    namespace: str | None,
    write: bool,
    org_id: str,
) -> GitConnection | None:
    """Steps 2 to 4 of ``for_app``: the connection for a repository, as it is set up now."""
    found = [
        (covers(r, repo), r)
        for r in await rows(session, org_id)
        if serves(r, cluster_id, namespace)
    ]
    # "All repositories" never writes: a pull request needs the repository to be listed.
    usable = [(score, r) for score, r in found if score > (1 if write else 0)]
    if not usable:
        return None
    best = max(score for score, _ in usable)
    closest = [r for score, r in usable if score == best]
    if not write:
        return closest[0]
    # Never a broader connection than the closest one: when that one only reads, so does KubeiQ.
    return next((r for r in closest if r.pull_requests and not r.all_repositories), None)


async def for_app(
    session: AsyncSession,
    cluster_id: str,
    app: App,
    *,
    namespace: str | None = None,
    write: bool = False,
    org_id: str = DEFAULT_ORG,
) -> GitConnection | None:
    """The connection a GitOps app of a cluster may use for its repository, or None. In order:

    1. the app is in one of the cluster's trusted GitOps namespaces, with its source object;
    2. the connection lists this cluster, and ``namespace`` (where the workload is) when it
       lists namespaces;
    3. the connection lists the repository or its owner. One for "all repositories" serves
       reading only;
    4. with ``write`` (a pull request or a comment) the closest connection must allow pull
       requests: a broader one is never used in its place.

    The caller makes sure the app really delivers the workload: ``gitops.delivering``.
    """
    placed = (app.namespace, app.source.namespace)
    return await _choose(session, cluster_id, placed, app.source.repo, namespace, write, org_id)


async def for_source(
    session: AsyncSession,
    cluster_id: str,
    source: ChangeSource,
    *,
    namespace: str | None = None,
    write: bool = False,
    org_id: str = DEFAULT_ORG,
) -> GitConnection | None:
    """``for_app`` for what a change recorded of the app that delivered it."""
    placed = (source.app_namespace, source.source_namespace)
    return await _choose(session, cluster_id, placed, source.repo, namespace, write, org_id)


async def for_owner(
    session: AsyncSession,
    cluster_id: str,
    owner: Owner,
    *,
    namespace: str | None = None,
    write: bool = False,
    org_id: str = DEFAULT_ORG,
) -> GitConnection | None:
    """``for_app`` for the owner a diagnosis recorded. One that was not believed then is not
    now."""
    if not (owner.trusted and owner.verified):
        return None
    placed = (owner.namespace, owner.source_namespace)
    return await _choose(session, cluster_id, placed, owner.repo, namespace, write, org_id)


async def for_opened(
    session: AsyncSession,
    cluster_id: str,
    host: str,
    path: str,
    *,
    namespace: str | None = None,
    org_id: str = DEFAULT_ORG,
) -> GitConnection | None:
    """The connection to ask what became of a pull request KubeiQ opened for a workload of
    ``namespace``. The repository was decided when it was opened (``for_app``); the connection
    is decided again each time, by steps 2 and 3, so one that no longer lists the cluster, the
    namespace or the repository is no longer used, whichever opened the pull request."""
    if not repos.valid_path(path):
        return None
    return await _closest(session, cluster_id, Repo(host, path), namespace, False, org_id)


async def test(session: AsyncSession, row: GitConnection) -> TestResult:
    """Ask the host who the token is. Remembers the answer's login."""
    try:
        api = api_address(row.provider, row.host)  # type: ignore[arg-type]
        await asyncio.to_thread(http.checked_address, api)
        identity: Identity = await asyncio.to_thread(client(row).identity)
    except GitError as exc:
        return TestResult(ok=False, message=str(exc))
    row.login = identity.login
    await session.commit()
    return TestResult(ok=True, message=f"Connected as {identity.login}", login=identity.login)
