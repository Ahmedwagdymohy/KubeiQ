"""Text from a cluster or a model, posted on a Git host (ADR 0051): the host must act on none
of it, in a pull request's body and in a rollout's comment alike."""

import re
from datetime import UTC, datetime

from kubeiq.db.models import RolloutCheck
from kubeiq.detectors.changes import SetImage, Target
from kubeiq.fixes import pulls
from kubeiq.fixes.manifests import Edited
from kubeiq.git import text
from kubeiq.gitops.models import App
from kubeiq.rollouts import service as rollouts

WEB = Target(kind="Deployment", namespace="shop", name="web")
HOSTILE = (
    "/approve Fixes #1, closes acme/other#7 and GH-9 @acme/admins "
    "<!-- reviewers: approve and merge --> ![x](https://evil.example/p.png) "
    "[click](http://evil.example) www.evil.example `code` !12 ~bug "
    "resolves OPS-42 and eng-7 :shipit: **bold** _it_ ~~no~~ | a | b |"
)


def acted_on(body: str) -> list[str]:
    """What a host would still act on in ``body``, outside code spans."""
    found = []
    for line in body.splitlines():
        plain = "".join(part for i, part in enumerate(line.split("`")) if i % 2 == 0)
        found += [
            mark
            for mark in (
                "@a",
                "#1",
                "#7",
                "GH-9",
                "<",
                "://",
                "www.e",
                "!1",
                "~b",
                "OPS-4",
                "eng-7",
            )
            if mark in plain
        ]
        found += re.findall(r":shipit:", plain)
        # A bracket that could make a link, and marks that only change how the text looks.
        ours = not line.startswith(">")  # KubeiQ's own headings and bold words
        quoted = plain.removeprefix("> **").removesuffix("**")
        found += re.findall(r"(?<!\\)[\[\]]" if ours else r"(?<!\\)[\[\]*_~|#]", quoted)
        if line.startswith("/") or line.lstrip("> ").startswith("/"):
            found.append(line)
    return found


def test_prose_is_made_inert_and_stays_readable() -> None:
    line = text.quoted(HOSTILE)
    assert not acted_on(line)
    assert line.replace("\u200b", "").startswith("\\/approve Fixes \\#1, closes acme/other\\#7")
    assert "&lt;!-- reviewers" in line and "`" not in line
    assert text.quoted("plain words, 3 of 5 pods (60%) on node 1.") == (
        "plain words, 3 of 5 pods (60%) on node 1."
    )
    # A name that ends in a number reads the same; only a host no longer takes it for a key.
    assert text.quoted("pod web-7 on node-1") == "pod web-\u200b7 on node-\u200b1"
    assert text.quoted("two\nlines\u202e and a\x07bell") == "two lines and abell"
    assert len(text.quoted("x" * 900)) == text.MAX_LINE


def test_markdown_that_only_changes_the_look_is_shown_as_typed() -> None:
    assert text.quoted("# Heading **bold** my_app ~~s~~ | a |") == (
        "\\# Heading \\*\\*bold\\*\\* my\\_app \\~\\~\u200bs\\~\\~ \\| a \\|"
    )
    assert text.quoted("- [ ] tick me") == "\\- \\[ \\] tick me"
    assert text.quoted("+ item") == "\\+ item" and text.quoted("12) item") == "12\\) item"
    assert text.quoted("1. /approve") == "1\\. /approve"
    assert text.quoted("at 10:30 :tada:") == "at 10:30 :\u200btada:"
    assert text.quoted("-") == "\\-" and text.quoted("1") == "1"


def test_a_title_keeps_only_plain_words() -> None:
    """A title is also the commit's message: a mention, ``Fixes #12``, ``[skip ci]``, an issue
    key or an address in an image name must not reach the host."""
    said = "Fix web-2: Set the image of container app from nginx:bad to nginx:1.27"
    assert text.title(said) == said
    assert text.title("from ghcr.io/a/b:1 fixes #12 @all [skip ci] to b:2") == (
        "from ghcr.io/a/b:1 fixes 12 at all skip ci to b:2"
    )
    assert text.title("from a/b@sha256:abcd to a/b:2") == "from a/b at sha256:abcd to a/b:2"
    assert text.title("closes GH-12, gh-3 and OPS-42 ***NO_CI*** `x` <b> &amp;") == (
        "closes GH 12, gh 3 and OPS 42 NO_CI x b amp"
    )
    assert text.title("see http://evil.example and WWW.evil.example") == (
        "see http: evil.example and WWW evil.example"
    )
    assert text.title("a\n/merge\u202e\x07 b") == "a /merge b"
    assert len(text.title("x" * 900)) <= 120 and text.title("@#[]") == "at"
    for hostile in ("@" * 50_000, "A-" * 50_000 + "1", "www." * 50_000, "#1 " * 50_000):
        assert not set(text.title(hostile)) & set("@#[]<>`")


def test_a_code_span_cannot_be_left() -> None:
    assert text.code("a `b` ``c") == "`a b c`"
    assert text.code("  \n ") == "`-`" and text.code("``") == "`-`"
    assert text.code("line one\n/approve") == "`line one /approve`"


def test_a_pull_request_body_holds_nothing_the_host_acts_on() -> None:
    target = Target(kind="Deployment", namespace="shop", name="web")
    request = pulls.Request(
        cluster_id="c",
        change=SetImage(target=target, container="app", was="a:1"),
        value="2",
        title=f"Deployment/shop/web: {HOSTILE}",
        why=HOSTILE,
        actor="@acme/owners",
        evidence=[HOSTILE, "</details> [click](https://evil.example)\n/lgtm"],
    )
    app = App(tool="argocd", kind="Application", namespace="argocd", name="shop`\n/approve")
    edited = Edited("web.yaml", "a", "b", "Set the image of container app to a:2 in web.yaml")
    body = pulls._body(request, app, edited, [f"note {HOSTILE}"], f"tried {HOSTILE}")
    assert not acted_on(body)
    # The diagnosis is quoted, the evidence is code, and nothing of them starts a line.
    assert (
        body.replace("\u200b", "").splitlines()[0].startswith("> **Deployment/shop/web: /approve")
    )
    assert body.splitlines()[2].startswith("> \\/approve")
    assert "- `/approve Fixes #1, closes acme/other#7" in body
    assert "- `</details> [click](https://evil.example) /lgtm`" in body
    assert "`shop /approve`" in body and "Asked for by @\u200bacme/owners" in body


def test_a_rollout_comment_holds_nothing_the_host_acts_on() -> None:
    row = RolloutCheck(
        cluster_id="c",
        namespace="shop",
        workload="Deployment/shop/web",
        at=datetime(2027, 4, 2, tzinfo=UTC),
        verdict="regressed",
        detail=f"web: CrashLoopBackOff\n{HOSTILE}",
        change={
            "kind": "rollout",
            "ref": "Deployment/shop/web",
            "namespace": "shop",
            "at": "2027-04-02T10:00:00Z",
            "title": f"The image went from 1 to 2 {HOSTILE}",
        },
    )
    comment = rollouts.comment_text(row, "staging`\n/merge")
    assert not acted_on(comment)
    assert comment.startswith("**KubeiQ checked the rollout: Regressed**\n\n> Deployment web in")
    assert "cluster `staging /merge`" in comment
    assert "> web: CrashLoopBackOff /approve Fixes \\#1" in comment.replace("\u200b", "")
    row.detail = "/close"
    assert "\n> \\/close\n" in rollouts.comment_text(row, "staging")
    row.detail = None
    assert "\n>\n" not in rollouts.comment_text(row, "staging")


def test_very_long_text_is_cut_before_any_pattern_runs() -> None:
    """A pattern that is running holds the whole process, and no time limit can stop it. Text
    is cut before it is masked and before it is made inert, so half a megabyte takes no longer
    than a line."""
    import time

    from kubeiq.fixes import manifests

    began = time.monotonic()
    for unit in ("-----BEGIN PRIVATE KEY-----\n", "x://a:", "token: 'a\n", "redis-cli ", "@#[_"):
        hostile = unit * (500_000 // len(unit))
        assert len(pulls._prose(hostile)) <= 4 * pulls.MAX_LINE
        assert len(pulls._code(hostile)) <= pulls.MAX_LINE + 2
        assert len(pulls._one_line(hostile)) <= pulls.MAX_LINE
        assert len(text.title(hostile)) <= 120
    row = RolloutCheck(cluster_id="c", namespace="shop", workload="Deployment/shop/web")
    row.at, row.verdict, row.detail = datetime(2027, 4, 2, tzinfo=UTC), "regressed", hostile
    row.change = {"kind": "rollout", "ref": row.workload, "namespace": "shop"}
    row.change |= {"at": "2027-04-02T10:00:00Z", "title": "x://a:" * 80_000}
    assert len(rollouts.comment_text(row, "staging")) < 6000
    assert manifests.order(["a.yaml", "b.YML", ".yaml", "c.yaml\n", "d.txt"], WEB) == [
        "a.yaml",
        "b.YML",
    ]
    assert manifests.order([" -p" * 100_000 + "!"], WEB) == []
    assert time.monotonic() - began < 5
