"""Fix as a pull request (ADR 0051): the fix is written into the file Git holds, opened as one
pull request by someone who may, recorded, and never merged."""

import copy
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kubeiq.detectors.changes import SetImage, SetProbePort, SetResource, Target
from kubeiq.fixes import manifests, pulls
from kubeiq.fixes.manifests import ManifestError
from kubeiq.gitops.models import App, Resource, Source, State
from tests.fake_git import TOKEN, FakeGit
from tests.test_api_tokens import CLUSTER, member, new_token, sign_in, with_token
from tests.test_fixes import ENV, IMAGE, REF, WEB, in_db, investigated, recorded

WEB_YAML = """\
# The shop's front end. Owned by team web.
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
  labels: {app: web}   # keep in step with the Service
spec:
  replicas: 2
  template:
    spec:
      containers:
      - name: app
        image: "nginx:bad"  # pinned by release tooling
        resources:
          limits:
            memory: 128Mi
        readinessProbe:
          httpGet: {path: /healthz, port: 8080}
---
apiVersion: v1
kind: Service
metadata:
  name: web
spec:
  ports:
    - port: 80
"""
FILES = {"apps/shop/web.yaml": WEB_YAML, "apps/shop/README.md": "notes"}
MEMORY = SetResource(
    target=WEB, container="app", section="limits", resource="memory", was="128Mi", value="256Mi"
)


def changed_lines(edited: manifests.Edited) -> list[str]:
    return [
        line
        for line in edited.diff.splitlines()
        if line[:1] in "+-" and not line.startswith(("+++", "---"))
    ]


# --- writing the fix into YAML ----------------------------------------------------------------


def test_only_the_fixed_line_changes_and_comments_stay() -> None:
    edited = manifests.edit(dict(FILES), "apps/shop", IMAGE, None)
    assert edited.path == "apps/shop/web.yaml"
    assert changed_lines(edited) == [
        '-        image: "nginx:bad"  # pinned by release tooling',
        '+        image: "nginx:1.27"  # pinned by release tooling',
    ]
    assert not edited.warnings
    assert "# The shop's front end" in edited.after and "kind: Service" in edited.after


def test_a_resource_and_a_probe_port_are_written_the_same_way() -> None:
    edited = manifests.edit(dict(FILES), "./apps/shop/", MEMORY, None)
    assert changed_lines(edited) == ["-            memory: 128Mi", "+            memory: 256Mi"]
    probe = SetProbePort(
        target=WEB, container="app", probe="readiness", handler="httpGet", was=8080, port=80
    )
    edited = manifests.edit(dict(FILES), "apps/shop", probe, None)
    assert changed_lines(edited) == [
        "-          httpGet: {path: /healthz, port: 8080}",
        "+          httpGet: {path: /healthz, port: 80}",
    ]


def test_a_file_that_differs_from_the_cluster_is_not_guessed_at() -> None:
    files = {"apps/shop/web.yaml": WEB_YAML.replace("nginx:bad", "nginx:1.25")}
    with pytest.raises(ManifestError, match="does not hold what the cluster runs"):
        manifests.edit(files, "apps/shop", IMAGE, None)


def test_two_definitions_templates_and_missing_ones_are_refused() -> None:
    twice = dict(FILES) | {"apps/shop/overlay/web.yaml": WEB_YAML}
    with pytest.raises(ManifestError, match="more than once"):
        manifests.edit(twice, "apps/shop", IMAGE, None)
    template = {"chart/templates/web.yaml": "kind: Deployment\nmetadata:\n  name: {{ .Name }}\n"}
    with pytest.raises(ManifestError, match="templates or could not be read"):
        manifests.edit(template, "chart", IMAGE, None)
    with pytest.raises(ManifestError, match="No file under apps/other"):
        manifests.edit({"apps/other/api.yaml": "kind: Service\n"}, "apps/other", IMAGE, None)


def test_kustomize_tags_and_name_prefixes() -> None:
    kustomization = (
        "resources:\n  - web.yaml\nnamePrefix: prod-\nimages:\n"
        "  - name: nginx\n    newTag: bad # bumped by CI\n"
    )
    files = dict(FILES) | {"apps/shop/kustomization.yaml": kustomization}
    prod = Target(kind="Deployment", namespace="shop", name="prod-web")
    change = SetImage(target=prod, container="app", was="nginx:bad", image="nginx:1.27")
    edited = manifests.edit(files, "apps/shop", change, None)
    assert edited.path == "apps/shop/kustomization.yaml"
    assert changed_lines(edited) == [
        "-    newTag: bad # bumped by CI",
        '+    newTag: "1.27" # bumped by CI',  # quoted: bare, it would be a number,
    ]
    assert "every workload" in edited.warnings[0]
    # Another field of the same object: found under its name without the prefix.
    memory = MEMORY.model_copy(update={"target": prod})
    assert manifests.edit(files, "apps/shop", memory, None).path == "apps/shop/web.yaml"


def test_a_helm_chart_in_git_gets_the_tag_in_its_values() -> None:
    files = {
        "charts/web/Chart.yaml": "name: web\n",
        "charts/web/values.yaml": (
            "image:\n  repository: nginx\n  tag: bad   # the release\nreplicas: 2\n"
        ),
        "charts/web/templates/deployment.yaml": "kind: Deployment\nmetadata:\n  name: {{ x }}\n",
    }
    edited = manifests.edit(files, "charts/web", IMAGE, None)
    assert edited.path == "charts/web/values.yaml"
    assert changed_lines(edited) == [
        "-  tag: bad   # the release",
        '+  tag: "1.27"   # the release',
    ]
    assert "values" in edited.warnings[0]
    odd = files | {"charts/web/values.yaml": "web:\n  img: nginx:bad\n"}
    with pytest.raises(ManifestError, match="No file under charts/web"):
        manifests.edit(odd, "charts/web", IMAGE, None)


def test_a_typed_tag_is_checked_like_in_the_cluster() -> None:
    ask = SetImage(target=WEB, container="app", was="nginx:bad")
    assert "nginx:1.27.3" in manifests.edit(dict(FILES), "apps/shop", ask, "1.27.3").after
    with pytest.raises(ManifestError):
        manifests.edit(dict(FILES), "apps/shop", ask, "1.27 && rm -rf /")


# --- through the API --------------------------------------------------------------------------

REPO = "https://github.com/acme/deploy.git"


def app(**source: Any) -> App:
    return App(
        tool="argocd",
        kind="Application",
        namespace="argocd",
        name="shop-web",
        sync="synced",
        health="degraded",
        source=Source(
            **({"kind": "git", "repo": REPO, "path": "apps/shop", "target": "main"} | source)
        ),
        resources=[Resource(kind="Deployment", namespace="shop", name="web", group="apps")],
    )


@pytest.fixture
def git(monkeypatch: pytest.MonkeyPatch) -> FakeGit:
    fake = FakeGit()
    fake.install(monkeypatch)
    fake.repo().commit("main", "Add the shop", dict(FILES))
    return fake


@pytest.fixture
def delivered(monkeypatch: pytest.MonkeyPatch) -> list[App]:
    apps = [app()]

    async def state_of(cluster_id: str, api: Any, fresh: bool = False, **_: Any) -> State:
        return State(tools=["argocd"], apps=apps)

    monkeypatch.setattr(pulls.gitops, "state_of", state_of)
    return apps


@pytest.fixture
def editor(client: TestClient) -> TestClient:
    member(client, "ed", ["shop"], role="editor")
    return sign_in(client, "ed", "ed-password")


def connect(client: TestClient, **more: Any) -> None:
    body = {"name": "Deploy", "provider": "github", "token": TOKEN, "pull_requests": True}
    body |= {"owners": ["acme"], "clusters": [CLUSTER]} | more
    assert client.post("/api/v1/settings/git", json=body).status_code == 201


def url(investigation: str, tail: str = "") -> str:
    return f"/api/v1/investigations/{investigation}/pull-requests{tail}"


def preview(browser: TestClient, investigation: str, **more: Any) -> Any:
    return browser.post(url(investigation, "/preview"), json={"incident_id": REF} | more)


def open_pull(browser: TestClient, investigation: str, digest: str, **more: Any) -> Any:
    return browser.post(url(investigation), json={"incident_id": REF, "digest": digest} | more)


def managed(investigation: str) -> None:
    """Say on the stored diagnosis that Argo CD delivers the workload."""
    from kubeiq.db.models import Investigation

    async def mark(session: Any) -> None:
        row = await session.get(Investigation, investigation)
        report = copy.deepcopy(row.report)
        report["diagnoses"][0]["managed_by"] = {
            "tool": "argocd",
            "kind": "Application",
            "namespace": "argocd",
            "name": "shop-web",
            "sync": "synced",
            "health": "degraded",
            "repo": REPO,
            "path": "apps/shop",
            "trusted": True,
            "verified": True,
        }
        row.report = report

    in_db(mark)


def test_preview_then_open_one_pull_request_and_nothing_else(
    client: TestClient, editor: TestClient, git: FakeGit, delivered: list[App]
) -> None:
    connect(client)
    investigation = investigated()
    managed(investigation)
    offer = editor.get(url(investigation), params={"incident_id": REF}).json()
    assert offer["available"] and offer["repo"] == "github.com/acme/deploy" and not offer["pulls"]

    shown = preview(editor, investigation)
    assert shown.status_code == 200, shown.text
    proposal = shown.json()
    assert proposal["path"] == "apps/shop/web.yaml" and proposal["base"] == "main"
    assert '+        image: "nginx:1.27"' in proposal["diff"]
    assert "Argo CD" in proposal["body"] and "does not merge" in proposal["body"]
    assert "Not tried on the cluster" in proposal["body"]  # cluster changes are off
    repo = git.repo()
    assert list(repo.branches) == ["main"] and not repo.pulls  # a preview writes nothing

    opened = open_pull(editor, investigation, proposal["digest"])
    assert opened.status_code == 201, opened.text
    pull = opened.json()
    assert pull["number"] == 1 and pull["state"] == "open" and pull["username"] == "ed"
    branch = next(b for b in repo.branches if b != "main")
    assert branch.startswith("kubeiq/fix-web-")
    assert "nginx:1.27" in repo.branches[branch]["apps/shop/web.yaml"]
    assert "nginx:bad" in repo.branches["main"]["apps/shop/web.yaml"]  # main is untouched
    assert repo.pulls[0]["base"] == "main" and repo.pulls[0]["branch"] == branch
    # Only reads, one branch, one commit, one pull request: no merge, no delete, no force.
    writes = [(m, u.split("/repos/acme/deploy")[1]) for m, u, _ in git.asked if m != "GET"]
    assert [m for m, _ in writes] == ["POST", "PUT", "POST"]
    assert [path.split("/")[1] for _, path in writes] == ["git", "contents", "pulls"]
    assert recorded("git.pull_request") == [
        ("ed", True, "Opened pull request 1 in github.com/acme/deploy: " + pull["summary"])
    ]
    again = editor.get(url(investigation), params={"incident_id": REF}).json()
    assert [p["number"] for p in again["pulls"]] == [1]
    # A later scan of the same workload shows the one that waits.
    later = investigated()
    assert [
        p["number"] for p in editor.get(url(later), params={"incident_id": REF}).json()["pulls"]
    ] == [1]


def test_a_repository_that_moved_since_the_review_opens_nothing(
    client: TestClient, editor: TestClient, git: FakeGit, delivered: list[App]
) -> None:
    connect(client)
    investigation = investigated()
    digest = preview(editor, investigation).json()["digest"]
    git.repo().commit(
        "main", "Tidy", {"apps/shop/web.yaml": WEB_YAML.replace("replicas: 2", "replicas: 3")}
    )
    answer = open_pull(editor, investigation, digest)
    assert answer.status_code == 409 and "Review it again" in answer.json()["detail"]
    assert not git.repo().pulls and list(git.repo().branches) == ["main"]
    assert recorded("git.pull_request")[-1][1] is False


def test_who_may_not_and_when_it_is_not_allowed(
    client: TestClient, editor: TestClient, git: FakeGit, delivered: list[App]
) -> None:
    investigation = investigated()
    managed(investigation)
    # No connection, then one that only reads.
    assert "No Git connection covers" in preview(editor, investigation).json()["detail"]
    offer = editor.get(url(investigation), params={"incident_id": REF}).json()
    assert not offer["available"] and "No Git connection" in offer["reason"]
    connect(client, pull_requests=False)
    answer = preview(editor, investigation)
    assert answer.status_code == 403 and "may not open pull requests" in answer.json()["detail"]

    connect(client, name="Writes")
    assert preview(editor, investigation).status_code == 200
    # A viewer, and an API token of the editor.
    member(client, "vi", ["shop"])
    viewer = sign_in(client, "vi", "vi-password")
    assert preview(viewer, investigation).status_code == 403
    assert not viewer.get(url(investigation), params={"incident_id": REF}).json()["available"]
    program = with_token(client, new_token(editor)["token"])
    assert preview(program, investigation).status_code == 403
    assert open_pull(program, investigation, "0" * 64).status_code == 403
    assert not git.repo().pulls
    assert ("vi", False) in [(who, ok) for who, ok, _ in recorded("git.pull_request")]


def test_what_is_refused_with_a_reason(
    client: TestClient, editor: TestClient, git: FakeGit, delivered: list[App]
) -> None:
    connect(client)
    # A typed value would sit in Git as plain text.
    answer = preview(editor, investigated(ENV), value="postgres://u:p@db/x")
    assert answer.status_code == 422 and "plain text" in answer.json()["detail"]
    investigation = investigated()
    # Pinned to a commit or a tag: no branch to propose to.
    delivered[0] = app(target="v1.4.0")
    assert "not a branch" in preview(editor, investigation).json()["detail"]
    delivered[0] = app(target="a" * 40)
    assert "pinned" in preview(editor, investigation).json()["detail"]
    # A chart from a Helm repository, and no app at all.
    delivered[0] = app(kind="helm", repo="https://charts.example.com", path=None)
    assert "not delivered from a Git repository" in preview(editor, investigation).json()["detail"]
    delivered.clear()
    assert "No Argo CD or Flux app delivers" in preview(editor, investigation).json()["detail"]
    # A token that may not push.
    delivered.append(app())
    git.repo().push = False
    assert "may not push" in preview(editor, investigation).json()["detail"]
    assert not git.repo().pulls


def test_gitlab_merge_requests_and_what_became_of_them(
    client: TestClient, editor: TestClient, git: FakeGit, delivered: list[App]
) -> None:
    host, token = "gitlab.example.com", "glpat-test-token-0002"
    git.tokens[host] = token
    repo = git.repo("platform/deploy", host)
    repo.commit("main", "Add the shop", dict(FILES))
    delivered[0] = app(repo=f"git@{host}:platform/deploy.git")
    connect(client, name="GitLab", provider="gitlab", host=host, token=token, owners=["platform"])
    investigation = investigated()
    proposal = preview(editor, investigation).json()
    pull = open_pull(editor, investigation, proposal["digest"]).json()
    assert pull["provider"] == "gitlab" and "/-/merge_requests/1" in pull["url"]
    assert "Opened merge request 1" in recorded("git.pull_request")[-1][2]
    repo.pulls[0]["state"] = "merged"
    seen = editor.get(url(investigation), params={"incident_id": REF}).json()["pulls"][0]
    assert seen["state"] == "merged" and seen["merged_at"]

    async def count(session: Any) -> pulls.Totals:
        return await pulls.totals(session)

    assert in_db(count).merged == 1


def test_a_connection_that_no_longer_covers_the_workload_is_not_asked(
    client: TestClient, editor: TestClient, git: FakeGit, delivered: list[App]
) -> None:
    """What became of a pull request was asked with the connection that opened it, by its id,
    whatever an admin had changed on it since."""
    connect(client)
    made = client.get("/api/v1/settings/git").json()[0]
    investigation = investigated()
    proposal = preview(editor, investigation).json()
    assert open_pull(editor, investigation, proposal["digest"]).status_code == 201
    git.repo().pulls[0]["state"] = "merged"
    body = {"name": "Deploy", "provider": "github", "pull_requests": True, "owners": ["acme"]}

    def state() -> str:
        async def stale(session: Any) -> None:
            from sqlalchemy import update

            from kubeiq.db.models import FixPullRequest

            await session.execute(update(FixPullRequest).values(checked_at=None))
            await session.commit()

        in_db(stale)
        found = editor.get(url(investigation), params={"incident_id": REF}).json()["pulls"]
        return str(found[0]["state"])

    asked = len(git.asked)
    for scope in (
        {"clusters": []},
        {"clusters": ["upload:other/other"]},
        {"clusters": [CLUSTER], "namespaces": ["bank"]},
        {"clusters": [CLUSTER], "owners": ["acme/other"]},
    ):
        assert (
            client.put(f"/api/v1/settings/git/{made['id']}", json=body | scope).status_code == 200
        )
        assert state() == "open", scope
    assert len(git.asked) == asked  # and the token went nowhere
    # Another connection that covers the workload now is asked in its place.
    connect(client, name="Read only", pull_requests=False)
    assert state() == "merged"


def test_a_title_holds_nothing_the_host_acts_on(
    client: TestClient, git: FakeGit, delivered: list[App]
) -> None:
    """An image name is any text, and the title is also the commit's message."""
    member(client, "dev", ["shop"])  # also connects the cluster
    connect(client)
    hostile = "nginx:1 fixes #12 [skip ci] closes OPS-42 @all"
    git.repo().commit(
        "main", "Tidy", {"apps/shop/web.yaml": WEB_YAML.replace("nginx:bad", hostile)}
    )
    change = SetImage(target=WEB, container="app", was=hostile, image="nginx:1.27")
    request = pulls.Request(
        cluster_id=CLUSTER, change=change, value=None, title="web", why="bad tag", actor="ed"
    )

    async def run(session: Any) -> pulls.Proposal:
        from kubeiq.clusters.registry import get_registry

        return await pulls.prepare(session, get_registry(), request)

    proposal = in_db(run)
    assert proposal.title == (
        "Fix web: Set the image of container app from nginx:1 fixes 12 skip ci closes OPS 42 "
        "at all to nginx:1.27"
    )
    assert f'-        image: "{hostile}"' in proposal.diff  # the exact value is in the diff


def test_secrets_in_the_evidence_never_reach_the_pull_request(
    client: TestClient, git: FakeGit, delivered: list[App]
) -> None:
    member(client, "dev", ["shop"])  # also connects the cluster
    connect(client)
    request = pulls.Request(
        cluster_id=CLUSTER,
        change=IMAGE,
        value=None,
        title="web: ImagePullBackOff",
        why="bad tag",
        actor="auto",
        evidence=["env DATABASE_URL=postgres://shop:hunter22@db/shop", "line two\nline three"],
        automatic=True,
    )

    async def run(session: Any) -> pulls.Proposal:
        from kubeiq.clusters.registry import get_registry

        return await pulls.prepare(session, get_registry(), request)

    body = in_db(run).body
    assert "hunter22" not in body and "line two line three" in body
    assert "KubeiQ opened this itself" in body


# --- a repository other people write to (review of Phase 2) -----------------------------------

ANCHORS = """\
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
spec:
  template:
    spec:
      containers:
      - name: app
        image: &image nginx:bad
        resources: &small
          limits:
            memory: 128Mi
      - name: sidecar
        image: *image
        resources: *small
      - name: proxy
        image: envoy:1
        resources:
          <<: *small
      - name: own
        image: nginx:bad
        resources:
          limits:
            memory: 128Mi
"""


def bomb(levels: int = 10) -> str:
    """A few hundred bytes that are nine to the power of ``levels`` values once written out."""
    lines = ["a: &a [x,x,x,x,x,x,x,x,x]"]
    for i in range(levels):
        now, was = chr(98 + i), chr(97 + i)
        lines.append(f"{now}: &{now} [{','.join(['*' + was] * 9)}]")
    return "\n".join(lines) + "\n"


def test_an_alias_bomb_is_refused_before_it_is_read() -> None:
    import time

    merged = "a: &a {k0: v}\n" + "".join(
        f"{chr(98 + i)}: &{chr(98 + i)}\n  <<: [{', '.join(['*' + chr(97 + i)] * 9)}]\n  k{i}: v\n"
        for i in range(10)
    )
    for hostile in (bomb(), merged, "a: &a [*a]\n"):
        began = time.monotonic()
        with pytest.raises(ManifestError, match="YAML aliases"):
            manifests.edit(
                {"apps/shop/web.yaml": WEB_YAML + "---\n" + hostile}, "apps/shop", IMAGE, None
            )
        assert time.monotonic() - began < 5
    # Also in a file that does not define the workload, and in the one Kustomize reads first.
    with pytest.raises(ManifestError, match=r"apps/shop/other\.yaml repeats"):
        other = "kind: Deployment\nmetadata: {name: api}\n" + bomb()
        manifests.edit(dict(FILES) | {"apps/shop/other.yaml": other}, "apps/shop", IMAGE, None)
    with pytest.raises(ManifestError, match=r"kustomization\.yaml repeats"):
        manifests.edit(
            dict(FILES) | {"apps/shop/kustomization.yaml": bomb()}, "apps/shop", IMAGE, None
        )


def test_ordinary_anchors_are_read_and_odd_values_do_not_break_it() -> None:
    labels = WEB_YAML.replace("labels: {app: web}", "labels: &labels {app: web}").replace(
        "  replicas: 2\n", "  replicas: 2\n  selector: {matchLabels: *labels}\n"
    )
    assert "*labels" in labels
    edited = manifests.edit({"apps/shop/web.yaml": labels}, "apps/shop", IMAGE, None)
    assert len(changed_lines(edited)) == 2
    # A date that is none, and brackets nested deeper than Python goes: not valid, not a crash.
    for broken in ("when: 2027-99-99\n", "deep: " + "[" * 3000 + "]" * 3000 + "\n"):
        files = dict(FILES) | {"apps/shop/odd.yaml": "kind: Deployment\n" + broken}
        assert manifests.edit(files, "apps/shop", IMAGE, None).path == "apps/shop/web.yaml"


def test_a_value_shared_through_an_anchor_is_never_edited() -> None:
    files = {"apps/shop/web.yaml": ANCHORS}

    def memory(container: str) -> SetResource:
        return MEMORY.model_copy(update={"container": container})

    def image(container: str) -> SetImage:
        return IMAGE.model_copy(update={"container": container})

    for change in (memory("app"), memory("sidecar"), memory("proxy"), image("app")):
        with pytest.raises(ManifestError, match=r"through a YAML anchor \(line (10|11|13)\)"):
            manifests.edit(dict(files), "apps/shop", change, None)
    with pytest.raises(ManifestError, match="through a YAML anchor"):
        manifests.edit(dict(files), "apps/shop", image("sidecar"), None)
    # A container with values of its own, in the same file, is still fixed: one line each.
    edited = manifests.edit(dict(files), "apps/shop", memory("own"), None)
    assert changed_lines(edited) == ["-            memory: 128Mi", "+            memory: 256Mi"]
    edited = manifests.edit(dict(files), "apps/shop", image("own"), None)
    assert changed_lines(edited) == ["-        image: nginx:bad", "+        image: nginx:1.27"]


def test_an_edit_stops_itself_when_it_takes_too_long(monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    with pytest.raises(ManifestError, match="took too long"):
        manifests.edit(dict(FILES), "apps/shop", IMAGE, None, until=time.monotonic() - 1)
    monkeypatch.setattr(manifests, "MAX_SECONDS", -1.0)
    with pytest.raises(ManifestError, match="took too long"):
        manifests.edit(dict(FILES), "apps/shop", IMAGE, None)
    monkeypatch.undo()
    assert manifests.edit(dict(FILES), "apps/shop", IMAGE, None).path  # and the limit is gone again


def test_a_hostile_file_in_the_repository_is_refused_fast(
    client: TestClient, editor: TestClient, git: FakeGit, delivered: list[App], monkeypatch: Any
) -> None:
    import time

    connect(client)
    investigation = investigated()
    git.repo().commit("main", "Tidy", {"apps/shop/web.yaml": WEB_YAML + "---\n" + bomb()})
    began = time.monotonic()
    answer = preview(editor, investigation)
    assert answer.status_code == 422 and "YAML aliases" in answer.json()["detail"]
    assert time.monotonic() - began < 10
    # The whole reading has a time limit of its own, which the work checks itself.
    git.repo().commit("main", "Back", dict(FILES))
    monkeypatch.setattr(pulls, "MAX_SECONDS", -1.0)
    answer = preview(editor, investigation)
    assert answer.status_code == 504 and "took too long" in answer.json()["detail"]
    assert not git.repo().pulls


def test_a_long_line_of_braces_does_not_freeze_the_edit(
    client: TestClient, editor: TestClient, git: FakeGit, delivered: list[App]
) -> None:
    """A pattern for ``{{ ... }}`` took minutes on one such line, and nothing can stop a
    pattern that is running. The check is two finds per line now."""
    import time

    braces = "{{" * 250_000  # 500 KB on one line, never closed
    began = time.monotonic()
    assert not manifests._is_template(braces)
    assert manifests._is_template(braces + " }}")
    assert not manifests._is_template("a: {{\nb: }}\n")  # a template stands on one line
    assert manifests._is_template("a: 1\nname: {{ .Values.name }}\n")
    for hostile in (braces, braces + "}}", "\n".join(["{{" * 500] * 500)):
        files = dict(FILES) | {"apps/shop/odd.yaml": "kind: Deployment\nx: " + hostile + "\n"}
        assert manifests.edit(files, "apps/shop", IMAGE, None).path == "apps/shop/web.yaml"
    # In the file that is changed, too.
    noted = {"apps/shop/web.yaml": WEB_YAML + "# " + braces}
    assert len(changed_lines(manifests.edit(dict(noted), "apps/shop", MEMORY, None))) == 2
    with pytest.raises(ManifestError, match="templates or could not be read"):
        closed = {"apps/shop/web.yaml": WEB_YAML + "# " + braces + "}}"}
        manifests.edit(closed, "apps/shop", MEMORY, None)
    assert time.monotonic() - began < 5
    # And through the preview of a pull request.
    connect(client)
    investigation = investigated()
    git.repo().commit("main", "Notes", {"apps/shop/odd.yaml": "kind: Deployment\nx: " + braces})
    began = time.monotonic()
    answer = preview(editor, investigation)
    assert time.monotonic() - began < 5
    assert answer.status_code == 200 and answer.json()["path"] == "apps/shop/web.yaml"


def test_what_is_shown_is_what_is_posted(
    client: TestClient, editor: TestClient, git: FakeGit, delivered: list[App]
) -> None:
    connect(client)
    investigation = investigated()
    proposal = preview(editor, investigation).json()
    assert (
        proposal["title"] == "Fix web: Set the image of container app from nginx:bad to nginx:1.27"
    )
    assert proposal["body"].startswith("> **")
    assert open_pull(editor, investigation, proposal["digest"]).status_code == 201
    posted = git.repo().pulls[0]
    assert (posted["title"], posted["body"]) == (proposal["title"], proposal["body"])


def test_one_open_pull_request_per_workload_and_a_limit_per_person(
    client: TestClient,
    editor: TestClient,
    git: FakeGit,
    delivered: list[App],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pulls, "MAX_AN_HOUR", 2)
    connect(client)
    investigation = investigated()

    def again() -> Any:
        return open_pull(editor, investigation, preview(editor, investigation).json()["digest"])

    assert again().status_code == 201
    second = again()  # the button is gone in the app; the API is asked directly
    assert second.status_code == 409 and "Pull request #1" in second.json()["detail"]
    assert "still open" in second.json()["detail"] and len(git.repo().pulls) == 1
    assert recorded("git.pull_request")[-1][1] is False
    # From another scan of the same workload too.
    other = investigated()
    assert open_pull(editor, other, preview(editor, other).json()["digest"]).status_code == 409
    # Closed or merged a moment ago: the host is asked, and it no longer stands in the way.
    git.repo().pulls[0]["state"] = "closed"
    assert again().status_code == 201
    git.repo().pulls[1]["state"] = "merged"
    third = again()
    assert third.status_code == 429 and "in an hour" in third.json()["detail"]
    assert len(git.repo().pulls) == 2

    # What KubeiQ opens itself is counted under its own name, not the person's.
    async def automatic(session: Any) -> int:
        from kubeiq.clusters.registry import get_registry

        request = pulls.Request(
            cluster_id=CLUSTER,
            change=IMAGE,
            value=None,
            title="web: ImagePullBackOff",
            why="bad tag",
            actor="ed",
            automatic=True,
        )
        return (await pulls.open_change_pull_request(session, get_registry(), request)).number

    assert in_db(automatic) == 3


def test_many_asks_in_a_row_are_slowed_down(
    client: TestClient, editor: TestClient, git: FakeGit, delivered: list[App], monkeypatch: Any
) -> None:
    from kubeiq.auth.deps import LoginThrottle
    from kubeiq.products.doctor import fixes as routes

    monkeypatch.setattr(routes, "_pull_asks", LoginThrottle(limit=2, window=300))
    connect(client)
    investigation = investigated()
    assert [preview(editor, investigation).status_code for _ in range(3)] == [200, 200, 429]
    assert preview(client, investigation).status_code == 200  # someone else is not slowed


def test_files_that_were_not_read_refuse_the_fix(
    client: TestClient,
    editor: TestClient,
    git: FakeGit,
    delivered: list[App],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connect(client)
    investigation = investigated()
    # Too large to read: it could define the workload a second time.
    large = "# " + "x" * (pulls.MAX_FILE_BYTES + 1) + "\n"
    git.repo().commit("main", "Add CRDs", {"apps/shop/crds.yaml": large})
    answer = preview(editor, investigation)
    assert answer.status_code == 422, answer.text
    assert (
        "did not read every file under apps/shop (apps/shop/crds.yaml)" in answer.json()["detail"]
    )
    assert "could be defined a second time" in answer.json()["detail"]
    del git.repo().branches["main"]["apps/shop/crds.yaml"]
    assert preview(editor, investigation).status_code == 200
    # More files than are read for one fix.
    git.repo().commit("main", "More", {"apps/shop/api.yaml": "kind: Service\n"})
    monkeypatch.setattr(pulls, "MAX_FILES", 1)
    assert "could be defined a second time" in preview(editor, investigation).json()["detail"]
    # A Kustomize tag is set in one known place: proposed, with the note, in the dialog too.
    kustomization = "resources: [web.yaml]\nimages:\n  - name: nginx\n    newTag: bad\n"
    git.repo().commit("main", "Kustomize", {"apps/shop/kustomization.yaml": kustomization})
    proposal = preview(editor, investigation).json()
    assert proposal["path"] == "apps/shop/kustomization.yaml"
    assert "The folder holds more files than KubeiQ read" in proposal["warnings"]
    assert "more files than KubeiQ read" in proposal["body"]


def test_a_revision_that_is_no_branch_name_is_never_sent_to_the_host(
    client: TestClient, editor: TestClient, git: FakeGit, delivered: list[App]
) -> None:
    connect(client)
    investigation = investigated()
    for revision in ("../../../user", "a/../b", "feature/.hidden", "x.lock", "a b", "a?b#c", "-x"):
        delivered[0] = app(target=revision)
        asked = len(git.asked)
        answer = preview(editor, investigation)
        assert answer.status_code == 422 and "not a branch name" in answer.json()["detail"]
        assert not [u for _, u, _ in git.asked[asked:] if "/ref/" in u or "/branches/" in u]
    git.repo().commit("release/1.x", "Branch", dict(FILES))
    delivered[0] = app(target="refs/heads/release/1.x")
    assert preview(editor, investigation).json()["base"] == "release/1.x"
