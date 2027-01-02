"""What KubeiQ reads from, and writes to, a Git host."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

ProviderName = Literal["github", "gitlab"]
PROVIDER_LABELS: dict[str, str] = {"github": "GitHub", "gitlab": "GitLab"}


class GitError(Exception):
    """The Git host did not do what was asked. The text is safe to show."""

    status: int | None = None  # the host's answer, when it was an error of its own


class NotFoundError(GitError):
    """No such repository, file or commit, or the token may not see it."""


class RefusedError(GitError):
    """The token is wrong, expired or not allowed to do this."""


class Commit(BaseModel):
    sha: str
    title: str  # the first line of its message, redacted
    author: str | None = None
    at: datetime | None = None
    url: str | None = None


class PullRequest(BaseModel):
    number: int
    title: str
    url: str
    author: str | None = None
    state: Literal["open", "merged", "closed"] = "open"
    merged_at: datetime | None = None
    head_sha: str | None = None


class TreeFile(BaseModel):
    path: str
    size: int | None = None


class FileContent(BaseModel):
    path: str
    text: str
    sha: str  # what the host needs to replace exactly this version


class FileEdit(BaseModel):
    """One file of a pull request: its whole new text, and the version it replaces."""

    path: str
    text: str
    replaces: str | None = None  # ``FileContent.sha``; None creates the file


class Identity(BaseModel):
    """Who a token is, as its host says."""

    login: str
    scopes: list[str] | None = None  # None: the host does not say (fine-grained tokens)
