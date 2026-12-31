"""Git connections an admin saves in Settings (ADR 0051).

The token is encrypted with the settings key and is write-only: no answer, log line or audit
record holds it. A connection is for one host, and optionally only for some organisations,
groups or repositories on it.
"""

import asyncio
import re
from datetime import datetime

from pydantic import BaseModel, Field, SecretStr, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.db.models import DEFAULT_ORG, GitConnection
from kubeiq.git import http
from kubeiq.git.client import GitClient, api_address, client_for
from kubeiq.git.models import GitError, Identity, ProviderName
from kubeiq.git.repos import Repo
from kubeiq.investigations.models import UtcDatetime
from kubeiq.settings.crypto import SecretError, decrypt, encrypt

MAX_CONNECTIONS = 20
MAX_OWNERS = 50
DEFAULT_HOSTS: dict[str, str] = {"github": "github.com", "gitlab": "gitlab.com"}
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,62}[A-Za-z0-9]|[A-Za-z0-9]")
_HOST = re.compile(
    r"(?=.{4,253}\Z)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+"
)
_OWNER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,99}(/[A-Za-z0-9_][A-Za-z0-9._-]{0,99}){0,7}")


class InvalidConnectionError(ValueError):
    """What was entered cannot be saved; the message is for the admin."""


class ConnectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    provider: ProviderName
    # Empty: github.com or gitlab.com. Otherwise the company's own server, without a path.
    host: str = Field(default="", max_length=300)
    # None keeps the saved one, when the connection is already there.
    token: SecretStr | None = Field(default=None, min_length=8, max_length=4096)
    # Organisations, groups or repositories this token is for. Empty: all it can see on the host.
    owners: list[str] = Field(default_factory=list, max_length=MAX_OWNERS)
    pull_requests: bool = False

    @field_validator("owners")
    @classmethod
    def _clean(cls, value: list[str]) -> list[str]:
        cleaned = sorted({v.strip().strip("/") for v in value if v.strip()})
        for owner in cleaned:
            if not _OWNER.fullmatch(owner) or ".." in owner:
                raise ValueError(f"{owner!r} is not an organisation, group or repository")
        return cleaned


class ConnectionOut(BaseModel):
    id: str
    name: str
    provider: ProviderName
    host: str
    token_set: bool = True
    token_hint: str
    owners: list[str]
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
        pull_requests=row.pull_requests,
        login=row.login,
        created_by=row.created_by,
        updated_at=row.updated_at,
    )


async def rows(session: AsyncSession) -> list[GitConnection]:
    query = select(GitConnection).where(GitConnection.org_id == DEFAULT_ORG)
    return list((await session.execute(query.order_by(GitConnection.name))).scalars())


async def find(session: AsyncSession, connection_id: str) -> GitConnection | None:
    query = select(GitConnection).where(
        GitConnection.org_id == DEFAULT_ORG, GitConnection.id == connection_id
    )
    return (await session.execute(query)).scalar_one_or_none()


async def save(
    session: AsyncSession, body: ConnectionIn, by: str, now: datetime, connection_id: str | None
) -> tuple[GitConnection, bool]:
    """Add a connection, or change the one with this id. True when it is new."""
    name = " ".join(body.name.split())
    if not _NAME.fullmatch(name):
        raise InvalidConnectionError(
            "Use letters, digits, spaces, dots, dashes and underscores in the name"
        )
    host = clean_host(body.provider, body.host)
    row = await find(session, connection_id) if connection_id else None
    if connection_id and row is None:
        raise InvalidConnectionError("There is no such connection")
    created = row is None
    if row is None:
        if body.token is None:
            raise InvalidConnectionError("Enter the access token")
        count = select(func.count()).select_from(GitConnection)
        if ((await session.execute(count)).scalar() or 0) >= MAX_CONNECTIONS:
            raise InvalidConnectionError(
                f"There are {MAX_CONNECTIONS} connections, the most allowed"
            )
        row = GitConnection(name=name, provider=body.provider, host=host, token="", created_by=by)
        session.add(row)
    elif body.token is None and (host != row.host or body.provider != row.provider):
        # A saved token is never sent to another host than the one it was entered for.
        raise InvalidConnectionError("Enter the access token for the new host")
    row.name, row.provider, row.host = name, body.provider, host
    row.owners = body.owners
    row.pull_requests = body.pull_requests
    if body.token is not None:
        value = body.token.get_secret_value().strip()
        row.token = encrypt(value)
        row.token_hint = value[-4:]
        row.login = None
    row.updated_at = now
    await session.commit()
    return row, created


async def remove(session: AsyncSession, connection_id: str) -> GitConnection | None:
    row = await find(session, connection_id)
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
    """How closely a connection fits a repository: 0 when it is not for it, more for a narrower
    match."""
    if row.host != repo.host:
        return 0
    owners = [o.lower() for o in row.owners or []]
    if not owners:
        return 1
    path = repo.path.lower()
    fits = [o for o in owners if path == o or path.startswith(o + "/")]
    return 1 + max(len(o) for o in fits) if fits else 0


async def for_repo(session: AsyncSession, repo: Repo, write: bool = False) -> GitConnection | None:
    """The connection to use for a repository; with ``write`` only one that may open pull
    requests."""
    found = [(covers(r, repo), r) for r in await rows(session)]
    usable = [(score, r) for score, r in found if score and (r.pull_requests or not write)]
    if not usable:
        return None
    return max(usable, key=lambda pair: pair[0])[1]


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
