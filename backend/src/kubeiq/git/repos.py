"""A repository as a GitOps tool writes it, as host and path."""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,99}")
_HOST = re.compile(
    r"(?=.{1,253}\Z)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*"
)
_SCP = re.compile(r"^(?:[A-Za-z0-9._-]+@)?([A-Za-z0-9.-]+):(?!/)(.+)$")
MAX_DEPTH = 8  # GitLab groups nest
# A repository on GitHub is "owner/name" and nothing else. A longer path there is another
# address of the API ("owner/name/pulls"), never a repository.
DEPTH: dict[str, int] = {"github": 2}


@dataclass(frozen=True)
class Repo:
    host: str  # lower case, without a port
    path: str  # "owner/name", or "group/subgroup/name" on GitLab

    @property
    def owner(self) -> str:
        return self.path.split("/")[0]


def valid_path(path: str, provider: str | None = None) -> bool:
    """``provider``: also not deeper than a repository can be on that kind of host."""
    if len(path) > 1000:
        return False
    parts = path.split("/")
    return 2 <= len(parts) <= DEPTH.get(provider or "", MAX_DEPTH) and all(
        _SEGMENT.fullmatch(p) and not p.endswith(".git") and ".." not in p for p in parts
    )


def parse(url: str | None) -> Repo | None:
    """``https://github.com/acme/deploy.git``, ``ssh://git@host/acme/deploy`` or
    ``git@host:acme/deploy.git``. None for anything else: a guess would query the wrong
    repository."""
    if not url or len(url) > 500:
        return None
    url = url.strip()
    if "://" in url:
        try:
            parts = urlsplit(url)
        except ValueError:
            return None
        if parts.scheme not in ("https", "http", "ssh", "git", "git+ssh"):
            return None
        host, path = (parts.hostname or "").lower(), parts.path
    elif found := _SCP.match(url):
        host, path = found.group(1).lower(), found.group(2)
    else:
        return None
    path = path.strip("/").removesuffix(".git")
    if not _HOST.fullmatch(host) or not valid_path(path):
        return None
    return Repo(host, path)
