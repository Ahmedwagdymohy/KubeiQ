"""The commit and pull request behind a change, and a folder's recent commits (ADR 0051).

Works with no AI model: the link is made from the revision a GitOps tool applied. What comes back
is text anyone with push access wrote: titles are bounded and redacted where they are read
(``git/client.py``) and are redacted again, with everything else, before a model sees them.
"""

import asyncio
import time
from datetime import datetime

from loguru import logger
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.changes.models import Change, ChangeSource
from kubeiq.git import connections, repos
from kubeiq.git.client import GitClient
from kubeiq.git.models import Commit, GitError, NotFoundError, PullRequest

LOOKUP_SECONDS = 8.0  # for all the changes of one scan
KEEP_SECONDS = 600.0
MAX_KEPT = 500
MAX_LOOKUPS = 6  # per scan


class Behind(BaseModel):
    """A commit with the pull request it came in with."""

    commit: Commit
    pull: PullRequest | None = None
    provider: str = "github"


class RecentCommits(BaseModel):
    connected: bool  # a Git connection covers the repository
    repo: str | None = None
    path: str | None = None
    commits: list[Behind] = []
    note: str | None = None  # why there is nothing, in words for the reader


_kept: dict[tuple[str, str, str], tuple[float, Behind | None]] = {}


def forget() -> None:
    _kept.clear()


def _look_up(client: GitClient, repo: str, sha: str) -> Behind | None:
    try:
        commit = client.commit(repo, sha)
    except NotFoundError:
        return None
    try:
        pulls = client.pulls_of(repo, commit.sha or sha)
    except GitError:
        pulls = []  # the token may read code and not pull requests
    return Behind(commit=commit, pull=pulls[0] if pulls else None, provider=client.provider)


def _cached(key: tuple[str, str, str]) -> tuple[bool, Behind | None]:
    found = _kept.get(key)
    if found and time.monotonic() - found[0] < KEEP_SECONDS:
        return True, found[1]
    return False, None


def _keep(key: tuple[str, str, str], value: Behind | None) -> None:
    if len(_kept) >= MAX_KEPT:
        _kept.pop(next(iter(_kept)))
    _kept[key] = (time.monotonic(), value)


async def behind(session: AsyncSession, repo_url: str | None, sha: str) -> Behind | None:
    """The commit ``sha`` of a repository, when a connection covers it. Never raises."""
    repo = repos.parse(repo_url)
    if repo is None:
        return None
    row = await connections.for_repo(session, repo)
    if row is None:
        return None
    key = (row.id, repo.path, sha)
    known, value = _cached(key)
    if known:
        return value
    try:
        client = connections.client(row)
        value = await asyncio.to_thread(_look_up, client, repo.path, sha)
    except GitError as exc:
        logger.debug("Git: commit of {} not read: {}", repo.path, exc)
        return None
    except Exception as exc:
        logger.warning("Git: commit lookup failed: {}", type(exc).__name__)
        return None
    _keep(key, value)
    return value


def apply(source: ChangeSource, found: Behind) -> None:
    source.commit_title = found.commit.title or None
    source.commit_author = found.commit.author
    source.commit_url = found.commit.url
    if found.pull:
        source.pull_number = found.pull.number
        source.pull_title = found.pull.title or None
        source.pull_url = found.pull.url or None


async def enrich(session: AsyncSession, changes: list[Change]) -> None:
    """Fill in the commit and pull request of changes a GitOps tool delivered. Bounded in number
    and in time, and never raises: a change without them is still a change."""
    wanted = [c.source for c in changes if c.source and c.source.commit and c.source.repo]
    try:
        async with asyncio.timeout(LOOKUP_SECONDS):
            for source in wanted[:MAX_LOOKUPS]:
                found = await behind(session, source.repo, source.commit or "")
                if found:
                    apply(source, found)
    except TimeoutError:
        logger.debug("Git: commit lookups took too long")
    except Exception as exc:
        logger.warning("Git: commit lookups failed: {}", type(exc).__name__)


async def recent(
    session: AsyncSession,
    repo_url: str | None,
    path: str | None,
    ref: str | None,
    since: datetime | None,
    most: int = 8,
) -> RecentCommits:
    """The last commits that touched a folder, each with its pull request."""
    repo = repos.parse(repo_url)
    if repo is None:
        return RecentCommits(connected=False, note="The app's source is not a Git repository")
    row = await connections.for_repo(session, repo)
    shown = f"{repo.host}/{repo.path}"
    if row is None:
        return RecentCommits(connected=False, repo=shown, path=path)

    def read() -> list[Behind]:
        client = connections.client(row)
        clean = (path or "").strip("/").removeprefix("./").strip("/") or None
        found = client.commits(repo.path, None if clean == "." else clean, ref, since, most)
        result = []
        for index, commit in enumerate(found):
            pulls: list[PullRequest] = []
            if index < 4:  # a request each: only for the newest
                try:
                    pulls = client.pulls_of(repo.path, commit.sha)
                except GitError:
                    pulls = []
            result.append(
                Behind(commit=commit, pull=pulls[0] if pulls else None, provider=client.provider)
            )
        return result

    try:
        commits = await asyncio.wait_for(asyncio.to_thread(read), LOOKUP_SECONDS * 2)
    except GitError as exc:
        return RecentCommits(connected=True, repo=shown, path=path, note=str(exc))
    except TimeoutError:
        return RecentCommits(
            connected=True, repo=shown, path=path, note="The Git host took too long"
        )
    return RecentCommits(connected=True, repo=shown, path=path, commits=commits)
