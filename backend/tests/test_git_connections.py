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
from kubeiq.gitops import trust as gitops_trust
from kubeiq.gitops.models import App, Resource, Source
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
    body = {"name": "Deploy repos", "provider": "github", "token": TOKEN}
    body |= {"owners": ["acme"], "clusters": [CLUSTER]} | more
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
    edit |= {"owners": ["acme"]}
    moved = client.put(f"{URL}/{made['id']}", json=edit)
    assert moved.status_code == 422 and "token for the new host" in moved.text
    renamed = client.put(f"{URL}/{made['id']}", json=edit | {"host": "", "pull_requests": True})
    assert renamed.status_code == 200 and renamed.json()["pull_requests"] is True
    assert client.put(f"{URL}/nope", json=edit | {"token": TOKEN}).status_code == 404
    for bad in ({"host": "github.com/acme"}, {"owners": ["../x"]}, {"name": "<b>"}, {"token": "x"}):
        assert (
            client.post(
                URL,
                json={"name": "B", "provider": "github", "token": TOKEN, "owners": ["acme"]} | bad,
            ).status_code
            == 422
        )
    assert (
        client.post(
            URL,
            json={"name": "Deploy repos", "provider": "gitlab", "token": TOKEN, "owners": ["a"]},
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


def argo(repo: str = "https://github.com/acme/deploy.git", namespace: str = "argocd") -> App:
    return App(
        tool="argocd",
        kind="Application",
        namespace=namespace,
        name="shop-web",
        source=Source(kind="git", repo=repo, path="apps/shop", target="main"),
        resources=[Resource(kind="Deployment", namespace="shop", name="web", group="apps")],
    )


def pick(app: App, write: bool = False, cluster: str = CLUSTER, namespace: str = "shop") -> Any:
    async def run() -> str | None:
        async with get_sessionmaker()() as session:
            row = await connections.for_app(session, cluster, app, namespace=namespace, write=write)
            return row.name if row else None

    return asyncio.run(run())


def test_the_narrowest_connection_is_used_and_only_for_its_host(
    client: TestClient, git: FakeGit
) -> None:
    add(client, name="Everything", owners=[], all_repositories=True)
    add(client, name="Acme", owners=["acme"], pull_requests=True)
    add(client, name="One repo", owners=["acme/deploy"])
    add(
        client,
        name="GitLab",
        provider="gitlab",
        host="gitlab.example.com",
        token=GITLAB_TOKEN,
        owners=["shop"],
    )
    assert pick(argo()) == "One repo"
    assert pick(argo("https://github.com/acme/other")) == "Acme"
    assert pick(argo("https://github.com/acme/other"), write=True) == "Acme"
    assert pick(argo("https://github.com/acme-evil/deploy")) == "Everything"
    assert pick(argo("git@gitlab.example.com:shop/web.git")) == "GitLab"
    assert pick(argo("https://bitbucket.org/acme/deploy")) is None
    # Review L7: the closest connection only reads, so nothing is written with a broader one.
    assert pick(argo(), write=True) is None


def test_a_repository_on_github_is_an_owner_and_a_name(client: TestClient, git: FakeGit) -> None:
    """A longer path there is another address of GitHub's API, never a repository."""
    deep = client.post(
        URL,
        json={"name": "B", "provider": "github", "token": TOKEN, "owners": ["acme/deploy/pulls"]},
    )
    assert deep.status_code == 422 and "On GitHub" in deep.text
    add(client, name="Acme", owners=["acme"], pull_requests=True)
    assert pick(argo("https://github.com/acme/deploy")) == "Acme"
    for longer in ("https://github.com/acme/deploy/pulls", "git@github.com:acme/a/b/c.git"):
        assert repos.parse(longer) is not None  # GitLab groups nest, and the host is not known yet
        assert pick(argo(longer)) is None and pick(argo(longer), write=True) is None
    assert repos.valid_path("acme/deploy", "github") and repos.valid_path("a/b/c", "gitlab")
    assert not repos.valid_path("acme/deploy/pulls", "github")
    assert not repos.valid_path("a/" * 2000 + "b")
    with pytest.raises(GitError, match="is not a repository"):
        GitHub("https://api.github.com", TOKEN).default_branch("acme/deploy/pulls")
    # A company's GitLab keeps its groups.
    add(client, name="GitLab", provider="gitlab", host="gitlab.example.com", token=GITLAB_TOKEN)
    add(
        client,
        name="Group",
        provider="gitlab",
        host="gitlab.example.com",
        token=GITLAB_TOKEN,
        owners=["acme/platform/shop"],
    )
    assert pick(argo("git@gitlab.example.com:acme/platform/shop/web.git")) == "Group"


def test_a_connection_lists_its_repositories_or_only_reads(
    client: TestClient, git: FakeGit
) -> None:
    """Review H1(a): "all repositories" is a separate choice that never writes."""
    body = {"name": "B", "provider": "github", "token": TOKEN}
    nothing = client.post(URL, json=body)
    assert nothing.status_code == 422 and "List the organisations" in nothing.text
    both = client.post(URL, json=body | {"all_repositories": True, "pull_requests": True})
    assert both.status_code == 422 and "only reads" in both.text
    mixed = client.post(URL, json=body | {"all_repositories": True, "owners": ["acme"]})
    assert mixed.status_code == 422
    for bad in ({"namespaces": ["Not_A_Namespace"]}, {"clusters": ["x" * 600]}):
        assert client.post(URL, json=body | {"owners": ["acme"]} | bad).status_code == 422
    made = add(client, name="Everything", owners=[], all_repositories=True)
    assert made["all_repositories"] is True and made["clusters"] == [CLUSTER]
    other = argo("https://github.com/other/private")
    assert pick(other) == "Everything"
    assert pick(other, write=True) is None

    # Even a row that was changed behind the API never writes for a repository it does not list.
    async def force() -> None:
        async with get_sessionmaker()() as session:
            row = (await connections.rows(session))[0]
            row.pull_requests = True
            await session.commit()

    asyncio.run(force())
    assert pick(other, write=True) is None


def test_a_connection_is_only_for_the_clusters_and_namespaces_it_lists(
    client: TestClient, git: FakeGit
) -> None:
    """Review H1(b): no cluster listed means none."""
    made = add(client, clusters=[])
    assert made["clusters"] == [] and pick(argo()) is None
    body = {"name": "Deploy repos", "provider": "github", "owners": ["acme"]}
    client.put(f"{URL}/{made['id']}", json=body | {"clusters": ["upload:other/other"]})
    assert pick(argo()) is None and pick(argo(), cluster="upload:other/other") == "Deploy repos"
    client.put(f"{URL}/{made['id']}", json=body | {"clusters": [CLUSTER], "namespaces": ["shop"]})
    assert pick(argo()) == "Deploy repos"
    assert pick(argo(), namespace="bank") is None
    activity = client.get("/api/v1/audit").text
    assert "for no cluster yet" in activity and "namespaces shop" in activity


def test_only_apps_in_the_tools_namespaces_reach_a_connection(
    client: TestClient, git: FakeGit
) -> None:
    """Review H1(c): whoever writes an app in their own namespace decides what repository it
    names, so it never unlocks the token unless an admin trusts that namespace."""
    add(client, pull_requests=True)
    forged = argo(namespace="team-a")
    assert pick(argo()) == "Deploy repos" and pick(argo(), write=True) == "Deploy repos"
    assert pick(forged) is None and pick(forged, write=True) is None
    # A Flux app in the tool's namespace that reads its repository from a tenant's source.
    borrowed = argo(namespace="flux-system")
    borrowed.source.namespace = "team-a"
    assert pick(borrowed) is None
    borrowed.source.namespace = "flux-system"
    assert pick(borrowed) == "Deploy repos"

    trust = f"{URL}/trust"
    assert client.get(trust).json() == []
    bad = client.put(trust, json={"cluster_id": CLUSTER, "namespaces": ["Team A"]})
    assert bad.status_code == 422
    saved = client.put(trust, json={"cluster_id": CLUSTER, "namespaces": ["argocd", "team-a"]})
    assert saved.status_code == 200 and saved.json()["namespaces"] == ["argocd", "team-a"]
    assert client.get(trust).json()[0]["cluster_id"] == CLUSTER
    assert pick(forged) == "Deploy repos"
    assert pick(borrowed) is None  # flux-system was taken off the list
    assert pick(forged, cluster="upload:other/other") is None  # trusted on that cluster only
    assert "settings.git.trust" in client.get("/api/v1/audit").text


def test_connections_and_the_gitops_state_are_kept_per_organisation(
    client: TestClient, git: FakeGit, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review L8."""
    add(client)

    async def run() -> None:
        async with get_sessionmaker()() as session:
            for index in range(connections.MAX_CONNECTIONS):
                body = connections.ConnectionIn(
                    name=f"Other {index}", provider="github", token=TOKEN, owners=["acme"]
                )
                await connections.save(
                    session, body, "root", datetime.now(UTC), None, org_id="other"
                )
            assert len(await connections.rows(session)) == 1
            assert len(await connections.rows(session, "other")) == connections.MAX_CONNECTIONS
            mine = (await connections.rows(session))[0]
            assert await connections.find(session, mine.id, "other") is None
            assert await connections.for_app(session, CLUSTER, argo(), org_id="other") is None
            # The other organisation being full does not stop this one.
            body = connections.ConnectionIn(
                name="Second", provider="github", token=TOKEN, owners=["acme"]
            )
            await connections.save(session, body, "admin", datetime.now(UTC), None)

    asyncio.run(run())

    api = FakeApi()
    monkeypatch.setattr(reading, "get_json", api.get_json)
    gitops.forget()
    api.serve(reading.ARGO_APPS, [application()])

    async def states() -> None:
        first = await gitops.state_of(CLUSTER, None)  # type: ignore[arg-type]
        api.serve(reading.ARGO_APPS, [])
        assert (await gitops.state_of(CLUSTER, None)).apps == first.apps  # type: ignore[arg-type]
        other = await gitops.state_of(CLUSTER, None, org_id="other")  # type: ignore[arg-type]
        assert first.apps and not other.apps

    asyncio.run(states())
    gitops.forget()


def test_the_api_takes_the_organisation_from_one_place(
    viewer: TestClient, git: FakeGit, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Today that place answers the one organisation of an install. The hosted version answers
    there from who is asking, and every route of Git, GitOps and rollouts follows."""
    from tests.conftest import AUTH

    client = TestClient(viewer.app, headers=AUTH)  # the viewer's fixture connects the cluster
    from kubeiq.api.v1 import git as git_api
    from kubeiq.api.v1 import gitops as gitops_api
    from kubeiq.api.v1 import rollouts as rollouts_api
    from kubeiq.auth import deps

    assert deps.org_of() == "default"
    mine = add(client)
    asked: list[str] = []

    async def state_of(cluster_id: str, api: Any, fresh: bool = False, org_id: str = "") -> Any:
        asked.append(org_id)
        return gitops.State(tools=[], apps=[])

    monkeypatch.setattr(gitops, "state_of", state_of)
    for module in (git_api, gitops_api, rollouts_api):
        monkeypatch.setattr(module, "org_of", lambda user=None: "other")
    assert client.get(URL).json() == []
    assert client.post(f"{URL}/{mine['id']}/test").status_code == 404
    assert client.delete(f"{URL}/{mine['id']}").status_code == 404
    theirs = add(client, name="Theirs")
    trust = {"cluster_id": CLUSTER, "namespaces": ["argocd", "team-a"]}
    assert client.put(f"{URL}/trust", json=trust).status_code == 200
    assert [t["namespaces"] for t in client.get(f"{URL}/trust").json()] == [["argocd", "team-a"]]
    where = {"cluster_id": CLUSTER, "namespace": "shop", "kind": "Deployment", "name": "web"}
    assert client.get("/api/v1/git/commits", params=where).status_code == 200
    assert client.get("/api/v1/gitops/apps", params={"cluster_id": CLUSTER}).status_code == 200
    assert client.get("/api/v1/gitops/owner", params=where).status_code == 200
    assert client.get("/api/v1/rollouts", params={"cluster_id": CLUSTER}).json() == []
    assert asked == ["other"] * 3
    monkeypatch.undo()

    async def run() -> None:
        async with get_sessionmaker()() as session:
            assert [r.id for r in await connections.rows(session)] == [mine["id"]]
            assert [r.id for r in await connections.rows(session, "other")] == [theirs["id"]]
            assert await gitops_trust.listed(session) == []
            assert await gitops_trust.namespaces(session, CLUSTER, "other") == ["argocd", "team-a"]

    asyncio.run(run())
    assert client.get(f"{URL}/trust").json() == []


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


def enrich(changes: list[Change], app: App | None = None) -> None:
    async def run() -> None:
        async with get_sessionmaker()() as session:
            for change in changes:
                assert change.source
                await service.enrich(session, CLUSTER, app or argo(change.source.repo), [change])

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
    add(
        client,
        name="GitLab",
        provider="gitlab",
        host="gitlab.example.com",
        token=GITLAB_TOKEN,
        owners=["platform/shop"],
    )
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
