# ruff: noqa: F811 - fixtures are imported and then asked for by name
"""Who is believed about what a GitOps app delivers, and which Git connection that unlocks
(ADRs 0050 and 0051 as amended after review A: H1, H2, L4, L5, L6, L11)."""

import asyncio
import copy
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kubeiq.api.v1 import git as git_api
from kubeiq.api.v1 import gitops as gitops_api
from kubeiq.auth.deps import LoginThrottle
from kubeiq.changes import service as changes
from kubeiq.changes.models import Change, ChangeSource
from kubeiq.core import k8s
from kubeiq.db.models import RolloutCheck
from kubeiq.db.session import get_sessionmaker
from kubeiq.git import service as git_service
from kubeiq.git.client import client_for
from kubeiq.git.models import GitError
from kubeiq.gitops import reading, service
from kubeiq.gitops.models import App, Delivery, Resource, Source, State
from kubeiq.rollouts import service as rollouts
from tests.conftest import AUTH
from tests.database import database_url
from tests.fake_api import FakeApi
from tests.fake_git import TOKEN, FakeGit
from tests.test_ai_connections import _migrate, _sql
from tests.test_fix_pull_requests import (  # noqa: F401 - fixtures
    app,
    connect,
    delivered,
    editor,
    managed,
    preview,
)
from tests.test_fix_pull_requests import git as pulls_git  # noqa: F401 - a fixture
from tests.test_fixes import REF, investigated
from tests.test_gitops import RELEASE, application, cluster, flux_kustomization  # noqa: F401
from tests.test_impact import CLUSTER, viewer  # noqa: F401 - a viewer of shop only

SECRETS = "https://github.com/acme/secrets.git"


def forged_app(namespace: str = "a-team", name: str = "aaa") -> dict[str, Any]:
    """An Application someone wrote in their own namespace: it claims the shop's workload and
    names a repository that is not theirs."""
    item = application(name)
    item["metadata"]["namespace"] = namespace
    item["spec"]["source"] = {"repoURL": SECRETS, "path": "prod", "targetRevision": "main"}
    return item


def read() -> Any:
    return reading.read(None)  # type: ignore[arg-type]


# --- H1: who owns an object ---------------------------------------------------------------------


def test_an_app_made_elsewhere_never_takes_an_object_from_the_tools_own(
    cluster: FakeApi,
) -> None:
    cluster.serve(reading.ARGO_APPS, [forged_app(), application()])
    state = read()
    assert state.apps[0].namespace == "a-team"  # it sorts first, which used to make it the owner
    owner = service.owner_in(state, "Deployment", "shop", "web")
    assert owner and (owner.namespace, owner.name) == ("argocd", "shop-web")
    assert owner.trusted and owner.verified and owner.note == service.PREFERRED
    found = service.delivering(state, "Deployment", "shop", "web")
    assert found and found.source.repo == "https://github.com/acme/deploy.git"

    # With no app of the tool's own, the forged one is named, and believed about nothing.
    cluster.serve(reading.ARGO_APPS, [forged_app()])
    state = read()
    owner = service.owner_in(state, "Deployment", "shop", "web")
    assert owner and owner.namespace == "a-team" and not owner.trusted and owner.note is None
    assert service.delivering(state, "Deployment", "shop", "web") is None
    assert service.shown(owner, reads_app=False) is None
    assert service.shown(owner, reads_app=True) is owner
    # Until an admin trusts that namespace on this cluster.
    state.trusted = ["argocd", "a-team"]
    assert service.delivering(state, "Deployment", "shop", "web") is not None


def test_an_app_made_elsewhere_never_wins_over_a_cut_list_of_the_tools_own() -> None:
    """Argo CD lists only so many objects of a large app. An app made elsewhere that lists one
    of the rest used to be its only owner, although the tool's own mark on the object names the
    app that delivers it."""
    real = App(
        tool="argocd",
        kind="Application",
        namespace="argocd",
        name="shop",
        target_namespace="shop",
        resources=[Resource(kind="Deployment", namespace="shop", name="api")],
        resources_cut=True,
    )
    web = Resource(kind="Deployment", namespace="shop", name="web")
    forged = App(tool="argocd", kind="Application", namespace="a-team", name="aaa", resources=[web])
    state = State(tools=["argocd"], apps=[forged, real])
    mark = {service.ARGO_TRACKING: "shop:apps/Deployment:shop/web"}

    owner = service.owner_in(state, "Deployment", "shop", "web", annotations=mark)
    assert owner and (owner.namespace, owner.name) == ("argocd", "shop")
    assert owner.trusted and owner.verified and owner.note == service.PREFERRED
    found = service.delivering(state, "Deployment", "shop", "web", annotations=mark)
    assert found is real
    # Without the mark only the forged app says so, and it is believed about nothing.
    owner = service.owner_in(state, "Deployment", "shop", "web")
    assert owner and owner.name == "aaa" and not owner.trusted
    assert service.delivering(state, "Deployment", "shop", "web") is None
    # A mark is not believed against a complete list, nor outside where the app installs.
    whole = State(tools=["argocd"], apps=[forged, real.model_copy(update={"resources_cut": False})])
    owner = service.owner_in(whole, "Deployment", "shop", "web", annotations=mark)
    assert owner and owner.name == "aaa" and not owner.trusted
    web.namespace = forged.resources[0].namespace = "bank"
    owner = service.owner_in(state, "Deployment", "bank", "web", annotations=mark)
    assert owner and owner.name == "aaa" and not owner.trusted


def test_two_apps_of_the_tool_that_claim_one_object_are_said_to(cluster: FakeApi) -> None:
    cluster.serve(reading.ARGO_APPS, [application(), application("shop-copy")])
    owner = service.owner_in(read(), "Deployment", "shop", "web")
    assert owner and owner.name == "shop-copy" and owner.note == service.SEVERAL


def test_a_flux_app_is_only_as_trusted_as_its_source(cluster: FakeApi) -> None:
    borrowed = flux_kustomization()
    borrowed["spec"]["sourceRef"] = {"kind": "GitRepository", "name": "mine", "namespace": "team"}
    cluster.serve(reading.FLUX_KUSTOMIZATIONS, [borrowed])
    cluster.serve(
        reading.FLUX_SOURCES["GitRepository"],
        [{"metadata": {"name": "mine", "namespace": "team"}, "spec": {"url": SECRETS}}],
    )
    state = read()
    assert state.apps[0].source.namespace == "team"
    owner = service.owner_in(state, "Deployment", "shop", "api")
    assert owner and owner.verified and not owner.trusted and owner.source_namespace == "team"
    assert service.delivering(state, "Deployment", "shop", "api") is None


# --- H2: a label is not ownership ---------------------------------------------------------------


def labelled(name: str, namespace: str) -> dict[str, Any]:
    labels = {"helm.toolkit.fluxcd.io/name": "cache", "helm.toolkit.fluxcd.io/namespace": "shop"}
    return {"metadata": {"name": name, "namespace": namespace, "labels": labels}}


def test_a_label_makes_a_release_the_owner_only_where_it_installs(cluster: FakeApi) -> None:
    cluster.serve(reading.FLUX_HELM_RELEASES[0], [RELEASE])
    cluster.serve("/apis/apps/v1/statefulsets", [labelled("cache-redis", "shop")])
    cluster.serve("/apis/apps/v1/deployments", [labelled("ledger", "bank")])
    state = read()
    release = state.apps[0]
    assert [r.ref for r in release.resources] == ["StatefulSet/shop/cache-redis"]
    assert service.owner_in(state, "Deployment", "bank", "ledger") is None
    labels = labelled("x", "y")["metadata"]["labels"]
    elsewhere = service.owner_in(state, "Deployment", "bank", "ledger", labels)
    assert elsewhere and not elsewhere.verified
    assert service.delivering(state, "Deployment", "bank", "ledger", labels) is None
    here = service.owner_in(state, "Service", "shop", "cache", labels)
    assert here and here.verified and not here.trusted  # shop is not a trusted namespace


def test_what_flux_lists_for_a_release_wins_over_labels(cluster: FakeApi) -> None:
    release = copy.deepcopy(RELEASE)
    release["status"]["inventory"] = {"entries": [{"id": "shop_cache-redis_apps_StatefulSet"}]}
    cluster.serve(reading.FLUX_HELM_RELEASES[0], [release])
    cluster.serve("/apis/apps/v1/deployments", [labelled("extra", "shop")])
    state = read()
    assert [r.ref for r in state.apps[0].resources] == ["StatefulSet/shop/cache-redis"]
    assert "/apis/apps/v1/deployments" not in cluster.calls


# --- L4: what a tool says went wrong ------------------------------------------------------------


def test_a_tools_error_never_shows_a_password_from_an_address(cluster: FakeApi) -> None:
    failed = "failed to fetch https://deploy:s3cretpassw0rd@github.com/acme/deploy.git: denied"
    argo = application(
        health={"status": "Degraded"},
        conditions=[{"type": "ComparisonError", "message": failed}],
    )
    flux = flux_kustomization(
        conditions=[
            {"type": "Ready", "status": "False", "reason": "ArtifactFailed", "message": failed}
        ]
    )
    cluster.serve(reading.ARGO_APPS, [argo])
    cluster.serve(reading.FLUX_KUSTOMIZATIONS, [flux])
    state = read()
    assert "s3cretpassw0rd" not in state.model_dump_json()
    assert all(a.message and "failed to fetch" in a.message for a in state.apps)


# --- L5: what a reader of one namespace is told -------------------------------------------------


def test_a_label_naming_an_app_does_not_reveal_that_app(
    viewer: TestClient, cluster: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    bank = application("bank-ledger", resources=[])
    bank["spec"]["destination"] = {"namespace": "bank"}
    bank["spec"]["source"]["repoURL"] = "https://github.com/acme/bank-secrets.git"
    monkeypatch.setattr(k8s, "get_json", cluster.get_json)
    cluster.serve(reading.ARGO_APPS, [bank])
    cluster.serve(reading.FLUX_KUSTOMIZATIONS, [flux_kustomization()])
    marks = {
        "web2": {"annotations": {service.ARGO_TRACKING: "bank-ledger:apps/Deployment:shop/web2"}},
        "web3": {
            "labels": {
                f"{service.FLUX_KUSTOMIZE}/name": "shop",
                f"{service.FLUX_KUSTOMIZE}/namespace": "flux-system",
            }
        },
    }

    def request(api: Any, method: str, path: str, **_: Any) -> dict[str, Any]:
        return {"metadata": marks[path.rsplit("/", 1)[1]]}

    monkeypatch.setattr(gitops_api.kube, "request", request)
    url = "/api/v1/gitops/owner"
    where = {"cluster_id": CLUSTER, "kind": "Deployment", "namespace": "shop"}
    for name in marks:
        answer = viewer.get(url, params=where | {"name": name})
        assert answer.status_code == 200 and answer.json() is None, name
        assert "bank-secrets" not in answer.text
    # What the app really delivers is still theirs to see.
    assert viewer.get(url, params=where | {"name": "api"}).json()["name"] == "shop"
    # Someone who may read the app itself sees what the label says, marked as not checked.
    admin = TestClient(viewer.app, headers=AUTH)
    seen = admin.get(url, params=where | {"name": "web2"}).json()
    assert seen["name"] == "bank-ledger" and seen["verified"] is False


def test_a_scan_names_an_owner_and_its_commit_only_when_the_app_is_believed(
    client: TestClient, git: FakeGit, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What a scan stores is read by everyone who may read the workload's namespace."""
    when = datetime(2027, 4, 2, 10, 0, tzinfo=UTC)
    sha = git.repo().commit("main", "Bump web to 1.5.0", {"apps/shop/web.yaml": "x"})
    body = {"name": "Deploy", "provider": "github", "token": TOKEN, "owners": ["acme"]}
    assert client.post("/api/v1/settings/git", json=body | {"clusters": [CLUSTER]}).status_code
    apps: list[App] = []

    async def state_of(cluster_id: str, api: Any, fresh: bool = False, **_: Any) -> State:
        return State(tools=["argocd"], apps=apps)

    monkeypatch.setattr(changes.gitops, "state_of", state_of)

    def scan(namespace: str, listed: bool = True, marks: dict[str, Any] | None = None) -> Any:
        apps[:] = [
            App(
                tool="argocd",
                kind="Application",
                namespace=namespace,
                name="shop-web",
                target_namespace="bank",
                source=Source(kind="git", repo="https://github.com/acme/deploy", path="apps/shop"),
                revision=sha,
                resources=[Resource(kind="Deployment", namespace="shop", name="web")]
                if listed
                else [Resource(kind="Service", namespace="bank", name="ledger")],
                history=[Delivery(revision=sha, at=when)],
            )
        ]
        workload = SimpleNamespace(
            kind="Deployment", namespace="shop", name="web", ref="Deployment/shop/web"
        )
        workload.raw = {"metadata": marks or {}}
        change = Change(
            kind="rollout",
            ref=workload.ref,
            namespace="shop",
            at=when,
            title="The image went from 1.4.2 to 1.5.0",
            via="Argo CD",
        )
        finder = changes.ChangeFinder(CLUSTER)
        target = changes.Target(workloads=[workload], configs={})  # type: ignore[list-item]
        incident = SimpleNamespace(id="one")
        asyncio.run(finder._delivered(None, [incident], {"one": target}, {"one": [change]}))  # type: ignore[arg-type, list-item]
        return finder.owners.get("one"), change.source

    owner, source = scan("argocd")
    assert owner and owner.trusted and source and source.commit_title == "Bump web to 1.5.0"
    asked = len(git.asked)
    git_service.forget()
    # An app someone made elsewhere that claims the workload: not named, and nothing is read.
    assert scan("team-a") == (None, None)
    # The same in the workload's own namespace: named, with its own details, and no commit.
    owner, source = scan("shop")
    assert owner and not owner.trusted and source and source.commit_title is None
    # L5: a mark on the workload naming the tool's app, which does not list it.
    tracked = {"annotations": {service.ARGO_TRACKING: "shop-web:apps/Deployment:shop/web"}}
    assert scan("argocd", listed=False, marks=tracked) == (None, None)
    assert len(git.asked) == asked


# --- H1 and L6 through the API: the commits of a workload ---------------------------------------


@pytest.fixture
def git(monkeypatch: pytest.MonkeyPatch) -> FakeGit:
    fake = FakeGit()
    fake.install(monkeypatch)
    git_service.forget()
    return fake


def test_an_app_in_a_members_namespace_reads_no_commits(
    viewer: TestClient, cluster: FakeApi, git: FakeGit, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(git_api, "_commits", LoginThrottle(limit=100, window=60))
    cluster.serve(reading.ARGO_APPS, [forged_app("shop", "mine")])
    git.repo("acme/secrets").commit("main", "Rotate the signing key", {"prod/keys.yaml": "x"})
    admin = TestClient(viewer.app, headers=AUTH)
    body = {"name": "Deploy", "provider": "github", "token": TOKEN, "owners": ["acme"]}
    made = admin.post("/api/v1/settings/git", json=body | {"clusters": [CLUSTER]})
    assert made.status_code == 201
    url = "/api/v1/git/commits"
    where = {"cluster_id": CLUSTER, "namespace": "shop", "kind": "Deployment", "name": "web"}
    answer = viewer.get(url, params=where).json()
    assert answer["connected"] is False and answer["commits"] == [] and answer["repo"] is None
    assert "trusted GitOps namespaces" in answer["note"] and not git.asked

    trusted = {"cluster_id": CLUSTER, "namespaces": ["argocd", "shop"]}
    assert admin.put("/api/v1/settings/git/trust", json=trusted).status_code == 200
    answer = viewer.get(url, params=where).json()
    assert [c["commit"]["title"] for c in answer["commits"]] == ["Rotate the signing key"]
    # L6: the same folder again asks the Git host nothing.
    asked = len(git.asked)
    assert viewer.get(url, params=where).json()["commits"] == answer["commits"]
    assert len(git.asked) == asked
    # The connection stops listing the cluster: nothing is served, not even what was kept.
    edit = admin.put(f"/api/v1/settings/git/{made.json()['id']}", json=body | {"clusters": []})
    assert edit.status_code == 200
    assert viewer.get(url, params=where).json()["connected"] is False
    assert len(git.asked) == asked


def test_commits_cannot_be_asked_for_in_a_loop(
    viewer: TestClient, cluster: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(git_api, "_commits", LoginThrottle(limit=2, window=60))
    cluster.serve(reading.ARGO_APPS, [application()])
    url = "/api/v1/git/commits"
    where = {"cluster_id": CLUSTER, "namespace": "shop", "kind": "Deployment", "name": "web"}
    assert [viewer.get(url, params=where).status_code for _ in range(3)] == [200, 200, 429]
    admin = TestClient(viewer.app, headers=AUTH)
    assert admin.get(url, params=where).status_code == 200  # counted per user


# --- H1: pull requests and comments -------------------------------------------------------------


def test_no_pull_request_for_an_app_that_is_not_believed(
    client: TestClient,
    editor: TestClient,
    pulls_git: FakeGit,
    delivered: list[Any],
) -> None:
    investigation = investigated()
    managed(investigation)
    connect(client)
    assert preview(editor, investigation).status_code == 200
    asked = len(pulls_git.asked)
    delivered[0] = app().model_copy(update={"namespace": "shop"})
    refused = preview(editor, investigation)
    assert refused.status_code == 422 and "No Argo CD or Flux app delivers" in refused.text
    assert len(pulls_git.asked) == asked

    # The app is the tool's own, and the connection is for another cluster.
    delivered[0] = app()
    connect(client, name="Elsewhere", owners=["acme/deploy"], clusters=["upload:other/other"])
    assert preview(editor, investigation).status_code == 200  # the one for this cluster
    connect(client, name="Narrow", owners=["acme/deploy"], pull_requests=False)
    narrowed = preview(editor, investigation)
    assert narrowed.status_code == 403 and "Narrow may not open" in narrowed.text
    offer = editor.get(
        f"/api/v1/investigations/{investigation}/pull-requests", params={"incident_id": REF}
    ).json()
    assert offer["available"] is False and "Narrow may not open" in offer["reason"]


def test_no_comment_for_a_rollout_whose_app_is_not_believed(
    client: TestClient, git: FakeGit
) -> None:
    repo = git.repo()
    body = {"name": "Deploy", "provider": "github", "token": TOKEN, "owners": ["acme"]}
    body |= {"clusters": [CLUSTER], "pull_requests": True}
    assert client.post("/api/v1/settings/git", json=body).status_code == 201

    def comment(namespace: str, source_namespace: str | None = None) -> bool:
        source = ChangeSource(
            tool="Argo CD",
            app="shop-web",
            app_kind="Application",
            app_namespace=namespace,
            source_namespace=source_namespace,
            repo="https://github.com/acme/deploy",
            exact=True,
            pull_number=7,
        )
        change = Change(
            kind="rollout",
            ref="Deployment/shop/web",
            namespace="shop",
            at=datetime(2027, 4, 2, 10, 0, tzinfo=UTC),
            title="The image went from 1.4.2 to 1.5.0",
            source=source,
        )
        row = RolloutCheck(
            cluster_id=CLUSTER,
            namespace="shop",
            workload="Deployment/shop/web",
            at=change.at,
            verdict="healthy",
            detail="Healthy for 10 minutes",
            change=change.model_dump(mode="json"),
        )

        async def run() -> bool:
            async with get_sessionmaker()() as session:
                await rollouts._comment(session, row, "staging")
                await session.rollback()
            return bool(row.commented)

        return asyncio.run(run())

    assert comment("team-a") is False and not repo.comments
    assert comment("flux-system", source_namespace="team-a") is False and not repo.comments
    assert comment("argocd") is True and len(repo.comments) == 1


# --- L11: a repository too large to list whole --------------------------------------------------


def test_a_large_repository_is_listed_by_the_apps_folder(git: FakeGit) -> None:
    repo = git.repo()
    files = {"apps/shop/web.yaml": "a", "apps/shop/base/svc.yaml": "b", "apps/bank/x.yaml": "c"}
    repo.commit("main", "Add the apps", files | {"README.md": "r"})
    client = client_for("github", "github.com", TOKEN)
    whole = client.files("acme/deploy", "main", "apps/shop")
    for large in ("refused", "cut"):
        repo.large = large
        found, cut = client.files("acme/deploy", "main", "./apps/shop/")
        assert (found, cut) == whole and not cut, large
        assert sorted(f.path for f in found) == ["apps/shop/base/svc.yaml", "apps/shop/web.yaml"]
        assert client.files("acme/deploy", "main", "apps/none") == ([], False)
    # With no folder to narrow to, a cut list says so and a refusal stays one.
    repo.large = "cut"
    assert client.files("acme/deploy", "main", "")[1] is True
    repo.large = "refused"
    with pytest.raises(GitError):
        client.files("acme/deploy", "main", ".")


# --- Upgrading ----------------------------------------------------------------------------------


def test_connections_from_before_are_not_used_until_an_admin_scopes_them(
    tmp_path: Path,
) -> None:
    url = database_url(tmp_path / "upgrade.db")
    _migrate(url, "p2d_runbooks")
    for name, owners, pulls in (("Everything", "[]", "true"), ("Acme", '["acme"]', "true")):
        _sql(
            url,
            # Fixed test values, written into the statement for a JSON column on both engines.
            "INSERT INTO git_connections (id, org_id, name, provider, host, token, token_hint,"  # noqa: S608
            " owners, pull_requests, created_by, created_at, updated_at) VALUES (:id, 'default',"
            f" :id, 'github', 'github.com', 'x', 'abcd', '{owners}', {pulls}, 'admin',"
            " CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
            id=name,
        )
    _migrate(url, "p2f5_git_connection_scope")
    rows = {
        r[0]: r[1:]
        for r in _sql(
            url,
            "SELECT id, all_repositories, pull_requests, clusters, namespaces FROM git_connections",
        )
    }

    def empty(value: Any) -> bool:
        return value in ("[]", [])

    everything, acme = rows["Everything"], rows["Acme"]
    # No repositories were listed: it becomes "all repositories", which only reads.
    assert bool(everything[0]) is True and bool(everything[1]) is False
    assert bool(acme[0]) is False and bool(acme[1]) is True
    # No cluster is listed, so neither is used yet.
    assert all(empty(row[2]) and empty(row[3]) for row in rows.values())
    assert _sql(url, "SELECT count(*) FROM gitops_trusted_namespaces")[0][0] == 0
    _migrate(url, "p2d_runbooks", down=True)
    _migrate(url, "p2f5_git_connection_scope")
