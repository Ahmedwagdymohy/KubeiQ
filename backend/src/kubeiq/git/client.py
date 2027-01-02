"""GitHub's and GitLab's REST APIs, as far as KubeiQ uses them.

Reads: who a token is, a commit, the pull requests it came in with, recent commits of a folder,
the files of a folder and one file. Writes: a branch, one commit on it, a pull request and a
comment on one. There is no merge, no force push and no delete here, on purpose (ADR 0051).

Everything blocks: call it from a thread. Text that comes back was written by anyone who can push
to the repository: it is bounded here and treated as untrusted by the callers.
"""

import base64
from datetime import datetime
from typing import Any
from urllib.parse import quote

from kubeiq.git import http
from kubeiq.git.models import (
    Commit,
    FileContent,
    FileEdit,
    GitError,
    Identity,
    NotFoundError,
    ProviderName,
    PullRequest,
    TreeFile,
)
from kubeiq.git.repos import valid_path
from kubeiq.security.redaction import redact

MAX_TITLE = 200
MAX_FILE_BYTES = 512 * 1024
MAX_TREE = 2000
MAX_BODY = 60_000  # GitHub takes 65,536 characters in a description


def _time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def title_of(message: Any) -> str:
    """The first line of a commit message or a title, bounded and with secrets taken out."""
    line = str(message or "").strip().splitlines()[0] if str(message or "").strip() else ""
    return redact(" ".join(line.split())[:MAX_TITLE])


def _name(value: Any) -> str | None:
    text = " ".join(str(value).split())[:80] if value else ""
    return text or None


def _seg(value: str) -> str:
    return quote(value, safe="")


def _file_path(path: str) -> str:
    """A path inside a repository: relative, no dot segments, nothing a URL would reinterpret."""
    clean = path.strip("/")
    parts = clean.split("/")
    if not clean or len(clean) > 400 or any(p in ("", ".", "..") for p in parts):
        raise GitError(f"{path!r} is not a path inside a repository")
    if any(ord(c) < 32 or c in "\\?#" for c in clean):
        raise GitError(f"{path!r} is not a path inside a repository")
    return clean


class GitClient:
    """One token on one host."""

    provider: ProviderName

    def __init__(self, api: str, token: str) -> None:
        self.api = api.rstrip("/")
        self._token = token

    # --- to be provided -----------------------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        raise NotImplementedError

    def identity(self) -> Identity:
        raise NotImplementedError

    def default_branch(self, repo: str) -> tuple[str, bool]:
        """The branch pull requests go to, and whether the token may push to the repository."""
        raise NotImplementedError

    def commit(self, repo: str, sha: str) -> Commit:
        raise NotImplementedError

    def pulls_of(self, repo: str, sha: str) -> list[PullRequest]:
        """The pull requests a commit came in with, merged ones first."""
        raise NotImplementedError

    def commits(
        self, repo: str, path: str | None, ref: str | None, since: datetime | None, most: int = 10
    ) -> list[Commit]:
        raise NotImplementedError

    def files(self, repo: str, ref: str, folder: str) -> tuple[list[TreeFile], bool]:
        """Every file under ``folder`` and whether there were more than could be listed."""
        raise NotImplementedError

    def file(self, repo: str, ref: str, path: str) -> FileContent:
        raise NotImplementedError

    def head(self, repo: str, branch: str) -> str:
        raise NotImplementedError

    def create_branch(self, repo: str, branch: str, sha: str) -> None:
        raise NotImplementedError

    def commit_files(self, repo: str, branch: str, message: str, edits: list[FileEdit]) -> str:
        """One commit, or one per file where the host has no other way. The last commit's id."""
        raise NotImplementedError

    def open_pull(self, repo: str, branch: str, base: str, title: str, body: str) -> PullRequest:
        raise NotImplementedError

    def pull(self, repo: str, number: int) -> PullRequest:
        raise NotImplementedError

    def comment(self, repo: str, number: int, body: str) -> None:
        raise NotImplementedError

    # --- shared -------------------------------------------------------------------------------

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        return http.call(method, f"{self.api}{path}", self._headers(), body)

    def _repo(self, repo: str) -> str:
        if not valid_path(repo, self.provider):
            raise GitError(f"{repo[:200]!r} is not a repository")
        return repo

    @staticmethod
    def _text(raw: Any, path: str) -> str:
        try:
            data = base64.b64decode(str(raw or ""), validate=False)
        except ValueError as exc:
            raise GitError(f"{path} could not be read") from exc
        if len(data) > MAX_FILE_BYTES:
            raise GitError(f"{path} is too large to change here")
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise GitError(f"{path} is not a text file") from exc


class GitHub(GitClient):
    provider: ProviderName = "github"

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def identity(self) -> Identity:
        data = self._call("GET", "/user")
        return Identity(login=str(data.get("login") or "unknown")[:80])

    def default_branch(self, repo: str) -> tuple[str, bool]:
        data = self._call("GET", f"/repos/{self._repo(repo)}")
        push = bool((data.get("permissions") or {}).get("push"))
        return str(data.get("default_branch") or "main"), push

    def _commit(self, data: dict[str, Any]) -> Commit:
        inner = data.get("commit") or {}
        author = inner.get("author") or {}
        return Commit(
            sha=str(data.get("sha") or ""),
            title=title_of(inner.get("message")),
            author=_name((data.get("author") or {}).get("login") or author.get("name")),
            at=_time(author.get("date")),
            url=data.get("html_url") if isinstance(data.get("html_url"), str) else None,
        )

    def commit(self, repo: str, sha: str) -> Commit:
        return self._commit(self._call("GET", f"/repos/{self._repo(repo)}/commits/{_seg(sha)}"))

    def _pull(self, data: dict[str, Any]) -> PullRequest:
        merged = _time(data.get("merged_at"))
        state = "merged" if merged or data.get("merged") else str(data.get("state") or "open")
        return PullRequest(
            number=int(data.get("number") or 0),
            title=title_of(data.get("title")),
            url=str(data.get("html_url") or ""),
            author=_name((data.get("user") or {}).get("login")),
            state="closed" if state == "closed" else "merged" if state == "merged" else "open",
            merged_at=merged,
            head_sha=(data.get("head") or {}).get("sha"),
        )

    def pulls_of(self, repo: str, sha: str) -> list[PullRequest]:
        data = self._call("GET", f"/repos/{self._repo(repo)}/commits/{_seg(sha)}/pulls?per_page=5")
        found = [self._pull(p) for p in data or [] if isinstance(p, dict)]
        return sorted(found, key=lambda p: p.state != "merged")

    def commits(
        self, repo: str, path: str | None, ref: str | None, since: datetime | None, most: int = 10
    ) -> list[Commit]:
        query = [f"per_page={max(1, min(most, 50))}"]
        if path:
            query.append(f"path={_seg(_file_path(path))}")
        if ref:
            query.append(f"sha={_seg(ref)}")
        if since:
            query.append(f"since={_seg(since.strftime('%Y-%m-%dT%H:%M:%SZ'))}")
        data = self._call("GET", f"/repos/{self._repo(repo)}/commits?{'&'.join(query)}")
        return [self._commit(c) for c in data or [] if isinstance(c, dict)]

    def files(self, repo: str, ref: str, folder: str) -> tuple[list[TreeFile], bool]:
        prefix = folder.strip("/").removeprefix("./").strip("/")
        prefix = "" if prefix in ("", ".") else prefix + "/"
        base = f"/repos/{self._repo(repo)}/git/trees"
        try:
            data = self._call("GET", f"{base}/{_seg(ref)}?recursive=1")
        except GitError as exc:
            # A repository too large to list whole is answered with 502.
            if exc.status not in (502, 504) or not prefix:
                raise
            data = {"truncated": True}
        under = ""
        if data.get("truncated") and prefix:
            # List only the app's folder: walk down to it, one level a request.
            sha = _seg(ref)
            for part in prefix.strip("/").split("/"):
                level = self._call("GET", f"{base}/{sha}")
                entry = next(
                    (
                        e
                        for e in level.get("tree") or []
                        if isinstance(e, dict) and e.get("path") == part and e.get("type") == "tree"
                    ),
                    None,
                )
                if entry is None or not isinstance(entry.get("sha"), str):
                    return [], False  # the repository has no such folder
                sha = _seg(entry["sha"])
            data, under, prefix = self._call("GET", f"{base}/{sha}?recursive=1"), prefix, ""
        found = [
            TreeFile(path=under + str(e["path"]), size=e.get("size"))
            for e in data.get("tree") or []
            if isinstance(e, dict)
            and e.get("type") == "blob"
            and str(e.get("path", "")).startswith(prefix)
        ]
        return found[:MAX_TREE], bool(data.get("truncated")) or len(found) > MAX_TREE

    def file(self, repo: str, ref: str, path: str) -> FileContent:
        clean = _file_path(path)
        data = self._call(
            "GET", f"/repos/{self._repo(repo)}/contents/{quote(clean)}?ref={_seg(ref)}"
        )
        if not isinstance(data, dict) or data.get("type") != "file":
            raise NotFoundError(f"{path} is not a file")
        return FileContent(
            path=clean, text=self._text(data.get("content"), clean), sha=str(data["sha"])
        )

    def head(self, repo: str, branch: str) -> str:
        data = self._call("GET", f"/repos/{self._repo(repo)}/git/ref/heads/{quote(branch)}")
        return str((data.get("object") or {}).get("sha") or "")

    def create_branch(self, repo: str, branch: str, sha: str) -> None:
        body = {"ref": f"refs/heads/{branch}", "sha": sha}
        self._call("POST", f"/repos/{self._repo(repo)}/git/refs", body)

    def commit_files(self, repo: str, branch: str, message: str, edits: list[FileEdit]) -> str:
        last = ""
        for edit in edits:
            body: dict[str, Any] = {
                "message": message,
                "content": base64.b64encode(edit.text.encode()).decode(),
                "branch": branch,
            }
            if edit.replaces:
                body["sha"] = edit.replaces
            path = quote(_file_path(edit.path))
            data = self._call("PUT", f"/repos/{self._repo(repo)}/contents/{path}", body)
            last = str((data.get("commit") or {}).get("sha") or "")
        return last

    def open_pull(self, repo: str, branch: str, base: str, title: str, body: str) -> PullRequest:
        sent = {"title": title[:250], "head": branch, "base": base, "body": body[:MAX_BODY]}
        sent["maintainer_can_modify"] = True  # type: ignore[assignment]
        return self._pull(self._call("POST", f"/repos/{self._repo(repo)}/pulls", sent))

    def pull(self, repo: str, number: int) -> PullRequest:
        return self._pull(self._call("GET", f"/repos/{self._repo(repo)}/pulls/{int(number)}"))

    def comment(self, repo: str, number: int, body: str) -> None:
        path = f"/repos/{self._repo(repo)}/issues/{int(number)}/comments"
        self._call("POST", path, {"body": body[:MAX_BODY]})


class GitLab(GitClient):
    provider: ProviderName = "gitlab"

    def _headers(self) -> dict[str, str]:
        return {"PRIVATE-TOKEN": self._token}

    def _project(self, repo: str) -> str:
        return f"/projects/{_seg(self._repo(repo))}"

    def identity(self) -> Identity:
        data = self._call("GET", "/user")
        return Identity(login=str(data.get("username") or "unknown")[:80])

    def default_branch(self, repo: str) -> tuple[str, bool]:
        data = self._call("GET", self._project(repo))
        access = data.get("permissions") or {}
        levels = [
            (access.get(k) or {}).get("access_level") or 0
            for k in ("project_access", "group_access")
        ]
        return str(data.get("default_branch") or "main"), max(levels) >= 30  # Developer

    def _commit(self, data: dict[str, Any]) -> Commit:
        return Commit(
            sha=str(data.get("id") or ""),
            title=title_of(data.get("title") or data.get("message")),
            author=_name(data.get("author_name")),
            at=_time(data.get("committed_date") or data.get("created_at")),
            url=data.get("web_url") if isinstance(data.get("web_url"), str) else None,
        )

    def commit(self, repo: str, sha: str) -> Commit:
        return self._commit(
            self._call("GET", f"{self._project(repo)}/repository/commits/{_seg(sha)}")
        )

    def _pull(self, data: dict[str, Any]) -> PullRequest:
        state = str(data.get("state") or "opened")
        return PullRequest(
            number=int(data.get("iid") or 0),
            title=title_of(data.get("title")),
            url=str(data.get("web_url") or ""),
            author=_name((data.get("author") or {}).get("username")),
            state="merged" if state == "merged" else "closed" if state == "closed" else "open",
            merged_at=_time(data.get("merged_at")),
            head_sha=data.get("sha"),
        )

    def pulls_of(self, repo: str, sha: str) -> list[PullRequest]:
        path = f"{self._project(repo)}/repository/commits/{_seg(sha)}/merge_requests"
        found = [self._pull(p) for p in self._call("GET", path) or [] if isinstance(p, dict)]
        return sorted(found[:5], key=lambda p: p.state != "merged")

    def commits(
        self, repo: str, path: str | None, ref: str | None, since: datetime | None, most: int = 10
    ) -> list[Commit]:
        query = [f"per_page={max(1, min(most, 50))}"]
        if path:
            query.append(f"path={_seg(_file_path(path))}")
        if ref:
            query.append(f"ref_name={_seg(ref)}")
        if since:
            query.append(f"since={_seg(since.strftime('%Y-%m-%dT%H:%M:%SZ'))}")
        data = self._call("GET", f"{self._project(repo)}/repository/commits?{'&'.join(query)}")
        return [self._commit(c) for c in data or [] if isinstance(c, dict)]

    def files(self, repo: str, ref: str, folder: str) -> tuple[list[TreeFile], bool]:
        prefix = folder.strip("/").removeprefix("./").strip("/")
        prefix = "" if prefix in ("", ".") else prefix
        found: list[TreeFile] = []
        for page in range(1, MAX_TREE // 100 + 1):
            query = f"ref={_seg(ref)}&recursive=true&per_page=100&page={page}"
            if prefix:
                query += f"&path={_seg(_file_path(prefix))}"
            data = self._call("GET", f"{self._project(repo)}/repository/tree?{query}") or []
            found += [
                TreeFile(path=str(e["path"]))
                for e in data
                if isinstance(e, dict) and e.get("type") == "blob" and e.get("path")
            ]
            if len(data) < 100:
                return found, False
        return found, True

    def file(self, repo: str, ref: str, path: str) -> FileContent:
        clean = _file_path(path)
        data = self._call(
            "GET", f"{self._project(repo)}/repository/files/{_seg(clean)}?ref={_seg(ref)}"
        )
        # GitLab replaces a file by the commit it was last changed in.
        sha = str(data.get("last_commit_id") or "")
        return FileContent(path=clean, text=self._text(data.get("content"), clean), sha=sha)

    def head(self, repo: str, branch: str) -> str:
        data = self._call("GET", f"{self._project(repo)}/repository/branches/{_seg(branch)}")
        return str((data.get("commit") or {}).get("id") or "")

    def create_branch(self, repo: str, branch: str, sha: str) -> None:
        self._call(
            "POST", f"{self._project(repo)}/repository/branches", {"branch": branch, "ref": sha}
        )

    def commit_files(self, repo: str, branch: str, message: str, edits: list[FileEdit]) -> str:
        actions = []
        for edit in edits:
            action: dict[str, Any] = {
                "action": "update" if edit.replaces else "create",
                "file_path": _file_path(edit.path),
                "content": edit.text,
            }
            if edit.replaces:
                action["last_commit_id"] = edit.replaces
            actions.append(action)
        body = {"branch": branch, "commit_message": message, "actions": actions}
        data = self._call("POST", f"{self._project(repo)}/repository/commits", body)
        return str(data.get("id") or "")

    def open_pull(self, repo: str, branch: str, base: str, title: str, body: str) -> PullRequest:
        sent = {
            "source_branch": branch,
            "target_branch": base,
            "title": title[:250],
            "description": body[:MAX_BODY],
        }
        return self._pull(self._call("POST", f"{self._project(repo)}/merge_requests", sent))

    def pull(self, repo: str, number: int) -> PullRequest:
        return self._pull(self._call("GET", f"{self._project(repo)}/merge_requests/{int(number)}"))

    def comment(self, repo: str, number: int, body: str) -> None:
        path = f"{self._project(repo)}/merge_requests/{int(number)}/notes"
        self._call("POST", path, {"body": body[:MAX_BODY]})


def api_address(provider: ProviderName, host: str) -> str:
    """Where a host's API is. github.com has its own host for it; an Enterprise server and every
    GitLab serve it under a path."""
    if provider == "github":
        return "https://api.github.com" if host == "github.com" else f"https://{host}/api/v3"
    return f"https://{host}/api/v4"


def client_for(provider: ProviderName, host: str, token: str) -> GitClient:
    kind = GitHub if provider == "github" else GitLab
    return kind(api_address(provider, host), token)
