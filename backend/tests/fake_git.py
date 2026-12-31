"""GitHub and GitLab as one small repository store, for code that calls ``git.http.call``.

``install`` replaces the one function every request goes through, so nothing leaves the machine.
It answers the paths KubeiQ uses, in each host's own shape, and keeps what was asked.
"""

import base64
import hashlib
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from kubeiq.git import http
from kubeiq.git.models import GitError, NotFoundError, RefusedError

TOKEN = "ghp_test-token-0001"  # noqa: S105 - not a credential


def _sha(*parts: str) -> str:
    return hashlib.sha1("\x00".join(parts).encode(), usedforsecurity=False).hexdigest()


@dataclass
class FakeRepo:
    default: str = "main"
    push: bool = True
    branches: dict[str, dict[str, str]] = field(default_factory=dict)  # branch -> path -> text
    heads: dict[str, str] = field(default_factory=dict)
    commits: list[dict[str, Any]] = field(default_factory=list)  # newest first
    pulls: list[dict[str, Any]] = field(default_factory=list)
    comments: list[tuple[int, str]] = field(default_factory=list)
    # A repository too large to list whole, as GitHub answers it: "refused" (502) or "cut".
    large: str = ""

    def commit(self, branch: str, message: str, files: dict[str, str], author: str = "dev") -> str:
        tree = self.branches.setdefault(branch, {})
        tree.update(files)
        sha = _sha(branch, message, str(len(self.commits)))
        when = f"2027-04-02T10:{len(self.commits):02d}:00Z"
        self.commits.insert(
            0,
            {"sha": sha, "message": message, "author": author, "paths": list(files), "at": when}
            | {"branch": branch},
        )
        self.heads[branch] = sha
        return sha


class FakeGit:
    def __init__(self) -> None:
        self.repos: dict[tuple[str, str], FakeRepo] = {}
        self.tokens: dict[str, str] = {"github.com": TOKEN}  # host -> the token it accepts
        self.asked: list[tuple[str, str, dict[str, str]]] = []
        self.fail: GitError | None = None

    def repo(self, path: str = "acme/deploy", host: str = "github.com") -> FakeRepo:
        return self.repos.setdefault((host, path), FakeRepo())

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(http, "call", self.call)
        monkeypatch.setattr(http, "checked_address", lambda url: "93.184.215.14")

    # --- the one entry point ------------------------------------------------------------------

    def call(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: dict[str, Any] | None = None,
        **_: Any,
    ) -> Any:
        parts = urlsplit(url)
        assert parts.scheme == "https"
        self.asked.append((method, url, dict(headers)))
        if self.fail:
            raise self.fail
        host = (parts.hostname or "").removeprefix("api.")
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        gitlab = "/api/v4" in parts.path
        sent = headers.get("PRIVATE-TOKEN") if gitlab else headers.get("Authorization", "")[7:]
        if sent != self.tokens.get(host):
            raise RefusedError(f"{host} refused the token: it is wrong, expired or not allowed")
        if gitlab:
            return self._gitlab(host, method, parts.path.split("/api/v4", 1)[1], query, body or {})
        path = parts.path.split("/api/v3", 1)[-1]
        return self._github(host, method, path, query, body or {})

    def _find(self, host: str, path: str) -> FakeRepo:
        if (host, path) not in self.repos:
            raise NotFoundError(f"{host} has no such repository or file")
        return self.repos[(host, path)]

    # --- GitHub -------------------------------------------------------------------------------

    def _github(
        self, host: str, method: str, path: str, query: dict[str, str], body: dict[str, Any]
    ) -> Any:
        if path == "/user":
            return {"login": "kubeiq-bot"}
        found = re.fullmatch(r"/repos/([^/]+/[^/]+)(/.*)?", path)
        assert found, path
        name, rest = found.group(1), found.group(2) or ""
        repo = self._find(host, name)
        web = f"https://{host}/{name}"

        def commit(c: dict[str, Any]) -> dict[str, Any]:
            return {
                "sha": c["sha"],
                "html_url": f"{web}/commit/{c['sha']}",
                "author": {"login": c["author"]},
                "commit": {"message": c["message"], "author": {"name": "X", "date": c["at"]}},
            }

        def pull(p: dict[str, Any]) -> dict[str, Any]:
            return {
                "number": p["number"],
                "title": p["title"],
                "html_url": f"{web}/pull/{p['number']}",
                "user": {"login": p.get("author", "dev")},
                "state": "closed" if p["state"] != "open" else "open",
                "merged": p["state"] == "merged",
                "merged_at": "2027-04-02T09:59:00Z" if p["state"] == "merged" else None,
                "head": {"sha": p.get("head")},
                "body": p.get("body"),
            }

        if rest == "":
            return {"default_branch": repo.default, "permissions": {"push": repo.push}}
        if found := re.fullmatch(r"/commits/([^/]+)/pulls", rest):
            return [pull(p) for p in repo.pulls if found.group(1) in p.get("commits", [])]
        if found := re.fullmatch(r"/commits/([^/]+)", rest):
            sha = unquote(found.group(1))
            hit = next((c for c in repo.commits if c["sha"].startswith(sha)), None)
            if not hit:
                raise NotFoundError("no such commit")
            return commit(hit)
        if rest == "/commits":
            want = unquote(query.get("path", ""))
            return [
                commit(c)
                for c in repo.commits
                if c["branch"] == query.get("sha", repo.default)
                and (not want or any(p.startswith(want) for p in c["paths"]))
            ][: int(query.get("per_page", 30))]
        if found := re.fullmatch(r"/git/trees/(.+)", rest):
            return self._trees(repo, unquote(found.group(1)), bool(query.get("recursive")))
        if found := re.fullmatch(r"/contents/(.+)", rest):
            file = unquote(found.group(1))
            if method == "PUT":
                if not repo.push:
                    raise RefusedError(f"{host} does not allow this token to do that")
                tree = repo.branches[body["branch"]]
                if file in tree and body.get("sha") != _sha(tree[file]):
                    raise GitError(f"{host} did not accept the change: {file} does not match")
                text = base64.b64decode(body["content"]).decode()
                return {
                    "commit": {"sha": repo.commit(body["branch"], body["message"], {file: text})}
                }
            tree = self._tree(repo, query["ref"])
            if file not in tree:
                raise NotFoundError("no such file")
            raw = base64.b64encode(tree[file].encode()).decode()
            return {"type": "file", "content": raw, "sha": _sha(tree[file])}
        if found := re.fullmatch(r"/git/ref/heads/(.+)", rest):
            branch = unquote(found.group(1))
            if branch not in repo.heads:
                raise NotFoundError("no such branch")
            return {"object": {"sha": repo.heads[branch]}}
        if rest == "/git/refs":
            return self._branch(repo, body["ref"].removeprefix("refs/heads/"), body["sha"], host)
        if rest == "/pulls":
            return pull(self._open(repo, body["head"], body["base"], body["title"], body["body"]))
        if found := re.fullmatch(r"/pulls/(\d+)", rest):
            return pull(self._pull(repo, int(found.group(1))))
        if found := re.fullmatch(r"/issues/(\d+)/comments", rest):
            repo.comments.append((int(found.group(1)), body["body"]))
            return {"id": len(repo.comments)}
        raise AssertionError(f"unexpected GitHub request: {method} {path}")

    # --- GitLab -------------------------------------------------------------------------------

    def _gitlab(
        self, host: str, method: str, path: str, query: dict[str, str], body: dict[str, Any]
    ) -> Any:
        if path == "/user":
            return {"username": "kubeiq-bot"}
        found = re.fullmatch(r"/projects/([^/]+)(/.*)?", path)
        assert found, path
        name, rest = unquote(found.group(1)), found.group(2) or ""
        repo = self._find(host, name)
        web = f"https://{host}/{name}"

        def commit(c: dict[str, Any]) -> dict[str, Any]:
            return {
                "id": c["sha"],
                "title": c["message"].splitlines()[0],
                "author_name": c["author"],
                "committed_date": c["at"],
                "web_url": f"{web}/-/commit/{c['sha']}",
            }

        def pull(p: dict[str, Any]) -> dict[str, Any]:
            return {
                "iid": p["number"],
                "title": p["title"],
                "web_url": f"{web}/-/merge_requests/{p['number']}",
                "author": {"username": p.get("author", "dev")},
                "state": {"open": "opened"}.get(p["state"], p["state"]),
                "merged_at": "2027-04-02T09:59:00Z" if p["state"] == "merged" else None,
                "sha": p.get("head"),
            }

        if rest == "":
            level = 30 if repo.push else 20
            return {
                "default_branch": repo.default,
                "permissions": {"project_access": {"access_level": level}, "group_access": None},
            }
        if found := re.fullmatch(r"/repository/commits/([^/]+)/merge_requests", rest):
            return [pull(p) for p in repo.pulls if found.group(1) in p.get("commits", [])]
        if found := re.fullmatch(r"/repository/commits/([^/]+)", rest):
            hit = next((c for c in repo.commits if c["sha"].startswith(found.group(1))), None)
            if not hit:
                raise NotFoundError("no such commit")
            return commit(hit)
        if rest == "/repository/commits" and method == "GET":
            want = query.get("path", "")
            return [
                commit(c)
                for c in repo.commits
                if c["branch"] == query.get("ref_name", repo.default)
                and (not want or any(p.startswith(want) for p in c["paths"]))
            ][: int(query.get("per_page", 20))]
        if rest == "/repository/commits":
            if not repo.push:
                raise RefusedError(f"{host} does not allow this token to do that")
            files = {a["file_path"]: a["content"] for a in body["actions"]}
            return {"id": repo.commit(body["branch"], body["commit_message"], files)}
        if rest == "/repository/tree":
            tree = self._tree(repo, query["ref"])
            want = query.get("path", "")
            page = int(query.get("page", 1))
            entries = [{"path": p, "type": "blob"} for p in tree if p.startswith(want)]
            return entries[(page - 1) * 100 : page * 100]
        if found := re.fullmatch(r"/repository/files/([^/]+)", rest):
            file, tree = unquote(found.group(1)), self._tree(repo, query["ref"])
            if file not in tree:
                raise NotFoundError("no such file")
            raw = base64.b64encode(tree[file].encode()).decode()
            return {"content": raw, "last_commit_id": repo.heads.get(query["ref"], "c0")}
        if found := re.fullmatch(r"/repository/branches/([^/]+)", rest):
            branch = unquote(found.group(1))
            if branch not in repo.heads:
                raise NotFoundError("no such branch")
            return {"commit": {"id": repo.heads[branch]}}
        if rest == "/repository/branches":
            return self._branch(repo, body["branch"], body["ref"], host)
        if rest == "/merge_requests":
            return pull(
                self._open(
                    repo,
                    body["source_branch"],
                    body["target_branch"],
                    body["title"],
                    body["description"],
                )
            )
        if found := re.fullmatch(r"/merge_requests/(\d+)", rest):
            return pull(self._pull(repo, int(found.group(1))))
        if found := re.fullmatch(r"/merge_requests/(\d+)/notes", rest):
            repo.comments.append((int(found.group(1)), body["body"]))
            return {"id": len(repo.comments)}
        raise AssertionError(f"unexpected GitLab request: {method} {path}")

    def _trees(self, repo: FakeRepo, ref: str, recursive: bool) -> dict[str, Any]:
        """A tree by branch, or by the id this gave for a folder (``tree:<branch>:<folder>/``)."""
        folder = ""
        if ref.startswith("tree:"):
            _, ref, folder = ref.split(":", 2)
        inside = {
            p[len(folder) :]: t for p, t in self._tree(repo, ref).items() if p.startswith(folder)
        }
        if recursive:
            if repo.large == "refused" and not folder:
                failed = GitError("github.com answered with an error (502)")
                failed.status = 502
                raise failed
            entries = [{"path": p, "type": "blob", "size": len(t)} for p, t in inside.items()]
            if repo.large == "cut" and not folder:
                return {"tree": entries[:1], "truncated": True}
            return {"tree": entries}
        level: dict[str, dict[str, Any]] = {}
        for path, text in inside.items():
            head, _, rest = path.partition("/")
            level[head] = (
                {"path": head, "type": "tree", "sha": f"tree:{ref}:{folder}{head}/"}
                if rest
                else {"path": head, "type": "blob", "size": len(text)}
            )
        return {"tree": list(level.values())}

    # --- shared -------------------------------------------------------------------------------

    @staticmethod
    def _tree(repo: FakeRepo, ref: str) -> dict[str, str]:
        if ref in repo.branches:
            return repo.branches[ref]
        for branch, head in repo.heads.items():
            if head == ref:
                return repo.branches[branch]
        raise NotFoundError("no such branch")

    @staticmethod
    def _branch(repo: FakeRepo, branch: str, sha: str, host: str) -> dict[str, Any]:
        if not repo.push:
            raise RefusedError(f"{host} does not allow this token to do that")
        if branch in repo.branches:
            raise GitError(f"{host} did not accept the change: Reference already exists")
        source = next(b for b, head in repo.heads.items() if head == sha)
        repo.branches[branch] = dict(repo.branches[source])
        repo.heads[branch] = sha
        return {"ref": f"refs/heads/{branch}"}

    @staticmethod
    def _open(repo: FakeRepo, head: str, base: str, title: str, body: str) -> dict[str, Any]:
        number = len(repo.pulls) + 1
        made = {"number": number, "title": title, "body": body, "state": "open", "base": base}
        made |= {"branch": head, "head": repo.heads[head], "commits": [repo.heads[head]]}
        repo.pulls.append(made)
        return made

    @staticmethod
    def _pull(repo: FakeRepo, number: int) -> dict[str, Any]:
        found = next((p for p in repo.pulls if p["number"] == number), None)
        if not found:
            raise NotFoundError("no such pull request")
        return found
