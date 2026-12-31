# ruff: noqa: F811 - the viewer fixture is imported and then asked for by name
"""Git connections (ADR 0051): a write-only token for one host, the commit and pull request
behind a change, and requests that only go where they were checked to go."""

import asyncio
import ipaddress
from datetime import UTC, datetime
from email.message import Message
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kubeiq.changes.models import Change, ChangeSource
from kubeiq.core import addresses, public_https
from kubeiq.db.session import get_sessionmaker
from kubeiq.git import connections, http, repos, service
from kubeiq.git.client import GitHub, GitLab, title_of
from kubeiq.git.models import GitError, NotFoundError, RefusedError
from kubeiq.gitops import reading
from kubeiq.gitops import service as gitops
from tests.fake_api import FakeApi
from tests.fake_git import TOKEN, FakeGit
from tests.test_gitops import application
from tests.test_impact import CLUSTER, viewer  # noqa: F401 - a viewer of shop only

URL = "/api/v1/settings/git"
GITLAB_TOKEN = "glpat-test-token-0002"  # noqa: S105 - not a credential


@pytest.fixture
def git(monkeypatch: pytest.MonkeyPatch) -> FakeGit:
    fake = FakeGit()
    fake.install(monkeypatch)
    service.forget()
    return fake


def test_repositories_are_read_from_any_way_they_are_written() -> None:
    same = repos.Repo("github.com", "acme/deploy")
    for url in (
        "https://github.com/acme/deploy.git",
        "https://GitHub.com/acme/deploy/",
        "ssh://git@github.com/acme/deploy",
        "git@github.com:acme/deploy.git",
    ):
        assert repos.parse(url) == same
    nested = repos.parse("https://gitlab.example.com/platform/teams/shop/deploy.git")
    assert nested == repos.Repo("gitlab.example.com", "platform/teams/shop/deploy")
    for bad in (
        None,
        "",
        "oci://ghcr.io/acme/charts",
        "https://github.com/acme",
        "https://github.com/acme/../secrets",
        "file:///etc/passwd",
        "git@github.com:/etc/passwd",
    ):
        assert repos.parse(bad) is None, bad


def test_titles_are_one_bounded_line_without_secrets() -> None:
    message = "Bump web to 1.5.0\n\nCo-authored-by: someone\npassword=hunter2hunter2"
    assert title_of(message) == "Bump web to 1.5.0"
    assert "hunter2hunter2" not in title_of("set password=hunter2hunter2 for the db")
    assert len(title_of("x" * 5000)) == 200 and title_of(None) == ""


# --- Settings ---------------------------------------------------------------------------------


def add(client: TestClient, **more: Any) -> dict[str, Any]:
    body = {"name": "Deploy repos", "provider": "github", "token": TOKEN} | more
    answer = client.post(URL, json=body)
    assert answer.status_code == 201, answer.text
    return dict(answer.json())


def test_the_token_is_saved_encrypted_and_never_comes_back(
    client: TestClient, git: FakeGit
) -> None:
    made = add(client, owners=["acme"])
    assert made["host"] == "github.com" and made["token_hint"] == TOKEN[-4:]
    assert made["pull_requests"] is False  # reading is the default; pull requests are opted into
    assert TOKEN not in client.get(URL).text

    async def stored() -> str:
        async with get_sessionmaker()() as session:
            return (await connections.rows(session))[0].token

    assert TOKEN not in asyncio.run(stored())
    tested = client.post(f"{URL}/{made['id']}/test").json()
    assert tested == {"ok": True, "message": "Connected as kubeiq-bot", "login": "kubeiq-bot"}
    assert git.asked[-1][1] == "https://api.github.com/user"
    activity = client.get("/api/v1/audit").text
    assert "settings.git.add" in activity and TOKEN not in activity


def test_a_saved_token_never_moves_to_another_host(client: TestClient, git: FakeGit) -> None:
    made = add(client)
    edit = {"name": "Deploy repos", "provider": "github", "host": "git.internal.example.com"}
    moved = client.put(f"{URL}/{made['id']}", json=edit)
    assert moved.status_code == 422 and "token for the new host" in moved.text
    renamed = client.put(f"{URL}/{made['id']}", json=edit | {"host": "", "pull_requests": True})
    assert renamed.status_code == 200 and renamed.json()["pull_requests"] is True
    assert client.put(f"{URL}/nope", json=edit | {"token": TOKEN}).status_code == 404
    for bad in ({"host": "github.com/acme"}, {"owners": ["../x"]}, {"name": "<b>"}, {"token": "x"}):
        assert (
            client.post(
                URL, json={"name": "B", "provider": "github", "token": TOKEN} | bad
            ).status_code
            == 422
        )
    assert (
        client.post(
            URL, json={"name": "Deploy repos", "provider": "gitlab", "token": TOKEN}
        ).status_code
        == 409
    )
    assert client.delete(f"{URL}/{made['id']}").status_code == 204
    assert client.get(URL).json() == []


def test_a_wrong_token_is_reported_in_words(client: TestClient, git: FakeGit) -> None:
    made = add(client, token=TOKEN + "-old")
    tested = client.post(f"{URL}/{made['id']}/test").json()
    assert tested["ok"] is False and "refused the token" in tested["message"]


def test_only_admins_reach_the_connections(viewer: TestClient, git: FakeGit) -> None:
    assert viewer.get(URL).status_code == 403
    assert (
        viewer.post(URL, json={"name": "x", "provider": "github", "token": TOKEN}).status_code
        == 403
    )


def test_the_narrowest_connection_is_used_and_only_for_its_host(
    client: TestClient, git: FakeGit
) -> None:
    add(client, name="Everything")
    add(client, name="Acme", owners=["acme"], pull_requests=True)
    add(client, name="One repo", owners=["acme/deploy"])
    add(client, name="GitLab", provider="gitlab", host="gitlab.example.com", token=GITLAB_TOKEN)

    async def pick(url: str, write: bool = False) -> str | None:
        async with get_sessionmaker()() as session:
            repo = repos.parse(url)
            assert repo
            row = await connections.for_repo(session, repo, write)
            return row.name if row else None

    assert asyncio.run(pick("https://github.com/acme/deploy")) == "One repo"
    assert asyncio.run(pick("https://github.com/acme/deploy", write=True)) == "Acme"
    assert asyncio.run(pick("https://github.com/acme-evil/deploy")) == "Everything"
    assert asyncio.run(pick("https://github.com/other/x", write=True)) is None
    assert asyncio.run(pick("git@gitlab.example.com:shop/web.git")) == "GitLab"
    assert asyncio.run(pick("https://bitbucket.org/acme/deploy")) is None


# --- The commit and pull request behind a change -------------------------------------------------


def delivered(repo: str, commit: str) -> Change:
    source = ChangeSource(
        tool="Argo CD", app="shop-web", app_kind="Application", app_namespace="argocd"
    )
    source.repo, source.commit, source.revision, source.exact = repo, commit, commit, True
    return Change(
        kind="rollout",
        ref="Deployment/shop/web",
        namespace="shop",
        at=datetime(2027, 4, 2, 10, 0, tzinfo=UTC),
        title="The image went from 1.4.2 to 1.5.0",
        source=source,
    )


def enrich(changes: list[Change]) -> None:
    async def run() -> None:
        async with get_sessionmaker()() as session:
            await service.enrich(session, changes)

    asyncio.run(run())


def test_a_change_gets_its_commit_and_pull_request_from_github(
    client: TestClient, git: FakeGit
) -> None:
    add(client)
    repo = git.repo()
    sha = repo.commit(
        "main",
        "Bump web to 1.5.0\n\ntoken=ghp_abcdefghijklmnopqrstuvwxyz0123456789",
        {"apps/shop/web.yaml": "x"},
        "maria",
    )
    repo.pulls.append(
        {
            "number": 41,
            "title": "Bump web to 1.5.0",
            "state": "merged",
            "commits": [sha],
            "author": "maria",
        }
    )
    change = delivered("https://github.com/acme/deploy.git", sha)
    other_host = delivered("https://gitlab.com/acme/deploy.git", sha)
    enrich([change, other_host])
    source = change.source
    assert source and source.commit_title == "Bump web to 1.5.0" and source.commit_author == "maria"
    assert source.commit_url == f"https://github.com/acme/deploy/commit/{sha}"
    assert (source.pull_number, source.pull_url) == (41, "https://github.com/acme/deploy/pull/41")
    # No connection covers the other host: nothing is asked of it, and no token goes there.
    assert other_host.source and other_host.source.commit_title is None
    assert all("gitlab.com" not in url for _, url, _ in git.asked)
    # A second scan asks nothing again.
    asked = len(git.asked)
    enrich([delivered("https://github.com/acme/deploy.git", sha)])
    assert len(git.asked) == asked


def test_the_same_from_a_companys_own_gitlab(client: TestClient, git: FakeGit) -> None:
    git.tokens["gitlab.example.com"] = GITLAB_TOKEN
    add(client, name="GitLab", provider="gitlab", host="gitlab.example.com", token=GITLAB_TOKEN)
    repo = git.repo("platform/shop/deploy", "gitlab.example.com")
    sha = repo.commit("main", "Raise the memory limit", {"k8s/web.yaml": "x"})
    repo.pulls.append(
        {"number": 7, "title": "Raise the memory limit", "state": "merged", "commits": [sha]}
    )
    change = delivered("git@gitlab.example.com:platform/shop/deploy.git", sha)
    enrich([change])
    assert change.source and change.source.pull_number == 7
    assert (
        change.source.pull_url
        == "https://gitlab.example.com/platform/shop/deploy/-/merge_requests/7"
    )
    asked = git.asked[-1]
    assert asked[1].startswith(
        "https://gitlab.example.com/api/v4/projects/platform%2Fshop%2Fdeploy/"
    )
    assert asked[2] == {"PRIVATE-TOKEN": GITLAB_TOKEN}


def test_a_failing_git_host_never_fails_the_scan(client: TestClient, git: FakeGit) -> None:
    add(client)
    git.fail = GitError("github.com answered with an error (500)")
    change = delivered("https://github.com/acme/deploy.git", "a" * 40)
    enrich([change])
    assert change.source and change.source.commit_title is None
    git.fail = None
    enrich([change])  # the commit does not exist: also fine, and remembered
    assert change.source.commit_title is None


def test_recent_commits_of_a_workloads_folder(
    viewer: TestClient, git: FakeGit, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = FakeApi()
    monkeypatch.setattr(reading, "get_json", api.get_json)
    gitops.forget()
    api.serve(reading.ARGO_APPS, [application()])
    where = {"cluster_id": CLUSTER, "namespace": "shop", "kind": "Deployment", "name": "web"}
    url = "/api/v1/git/commits"
    before = viewer.get(url, params=where).json()
    assert before["connected"] is False and before["repo"] == "github.com/acme/deploy"

    from tests.conftest import AUTH

    admin = TestClient(viewer.app, headers=AUTH)
    add(admin)
    repo = git.repo()
    repo.commit("main", "Unrelated", {"apps/bank/x.yaml": "x"})
    sha = repo.commit("main", "Bump web to 1.5.0", {"apps/shop/web.yaml": "x"})
    repo.pulls.append({"number": 41, "title": "Bump web", "state": "merged", "commits": [sha]})
    answer = viewer.get(url, params=where).json()
    assert [c["commit"]["title"] for c in answer["commits"]] == ["Bump web to 1.5.0"]
    assert answer["commits"][0]["pull"]["number"] == 41 and TOKEN not in str(answer)
    assert viewer.get(url, params=where | {"namespace": "bank"}).status_code == 403
    unmanaged = viewer.get(url, params=where | {"name": "other"}).json()
    assert unmanaged == {
        "connected": False,
        "repo": None,
        "path": None,
        "commits": [],
        "note": "No GitOps app delivers this workload",
    }


# --- Where requests may go ---------------------------------------------------------------------


def resolves(monkeypatch: pytest.MonkeyPatch, *found: str) -> None:
    monkeypatch.setattr(addresses, "resolve", lambda url: [ipaddress.ip_address(a) for a in found])


def test_addresses_are_checked_before_a_token_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    resolves(monkeypatch, "140.82.121.6")
    assert str(http.checked_address("https://api.github.com/user")) == "140.82.121.6"
    with pytest.raises(GitError, match="https://"):
        http.checked_address("http://github.example.com/api/v3")
    # A company's own server may be on its network.
    resolves(monkeypatch, "10.20.0.5")
    assert str(http.checked_address("https://git.internal.example.com/api/v4")) == "10.20.0.5"
    # github.com answering from a private address is someone else's DNS.
    with pytest.raises(GitError, match="public address"):
        http.checked_address("https://api.github.com/user")
    for never in ("169.254.169.254", "127.0.0.1", "0.0.0.0", "fd00:ec2::254", "100.100.100.200"):  # noqa: S104
        resolves(monkeypatch, "10.20.0.5", never)
        with pytest.raises(GitError, match="not an address KubeiQ calls"):
            http.checked_address("https://git.internal.example.com/api/v4")


def test_answers_become_words_and_redirects_are_not_followed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolves(monkeypatch, "140.82.121.6")
    sent: list[tuple[str, str, dict[str, str]]] = []
    answer = {"status": 200, "body": b'{"login": "bot"}', "headers": {}}

    def send(
        method: str, url: str, address: Any, headers: dict[str, str], body: Any = None, **_: Any
    ) -> public_https.Answer:
        sent.append((method, url, headers))
        message = Message()
        for key, value in answer["headers"].items():  # type: ignore[attr-defined]
            message[key] = value
        return public_https.Answer(answer["status"], message, answer["body"])  # type: ignore[arg-type]

    monkeypatch.setattr(public_https, "send", send)
    github = GitHub("https://api.github.com", TOKEN)
    assert github.identity().login == "bot"
    assert sent[0][2]["Authorization"] == f"Bearer {TOKEN}"
    for status, error, words in (
        (401, RefusedError, "refused the token"),
        (403, RefusedError, "does not allow this token"),
        (404, NotFoundError, "no such repository"),
        (302, GitError, "redirect"),
        (500, GitError, "error \\(500\\)"),
    ):
        answer["status"] = status
        with pytest.raises(error, match=words) as raised:
            github.identity()
        assert TOKEN not in str(raised.value)
    answer.update(status=403, headers={"X-RateLimit-Remaining": "0"})
    with pytest.raises(GitError, match="limiting requests"):
        github.identity()
    answer.update(status=422, headers={}, body=b'{"message": "Reference already exists"}')
    with pytest.raises(GitError, match="Reference already exists"):
        github.create_branch("acme/deploy", "kubeiq/fix", "a" * 40)
    # Paths that would leave the repository never become a request.
    count = len(sent)
    gitlab = GitLab("https://gitlab.com/api/v4", GITLAB_TOKEN)
    for path in ("../other", "a/../../b", "/", "a\\b", "a?ref=x"):
        with pytest.raises(GitError):
            gitlab.file("acme/deploy", "main", path)
    with pytest.raises(GitError):
        github.default_branch("acme/../../user")
    assert len(sent) == count
