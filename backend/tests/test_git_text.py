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

HOSTILE = (
    "/approve Fixes #1, closes acme/other#7 and GH-9 @acme/admins "
    "<!-- reviewers: approve and merge --> ![x](https://evil.example/p.png) "
    "[click](http://evil.example) www.evil.example `code` !12 ~bug"
)


def acted_on(body: str) -> list[str]:
    """What a host would still act on in ``body``, outside code spans."""
    found = []
    for line in body.splitlines():
        plain = "".join(part for i, part in enumerate(line.split("`")) if i % 2 == 0)
        found += [
            mark
            for mark in ("@a", "#1", "#7", "GH-9", "<", "://", "www.e", "!1", "~b")
            if mark in plain
        ]
        found += re.findall(r"(?<!\\)[\[\]]", plain)  # a bracket that could make a link
        if line.startswith("/") or line.lstrip("> ").startswith("/"):
            found.append(line)
    return found


def test_prose_is_made_inert_and_stays_readable() -> None:
    line = text.quoted(HOSTILE)
    assert not acted_on(line)
    assert line.replace("\u200b", "").startswith("\\/approve Fixes #1, closes acme/other#7")
    assert "&lt;!-- reviewers" in line and "`" not in line
    assert text.quoted("plain words, 3 of 5 pods (60%) on node-1") == (
        "plain words, 3 of 5 pods (60%) on node-1"
    )
    assert text.quoted("two\nlines\u202e and a\x07bell") == "two lines and abell"
    assert len(text.quoted("x" * 900)) == text.MAX_LINE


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
    assert body.splitlines()[0].startswith("> **Deployment/shop/web: /approve")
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
    assert "> web: CrashLoopBackOff /approve Fixes #1" in comment.replace("\u200b", "")
    row.detail = "/close"
    assert "\n> \\/close\n" in rollouts.comment_text(row, "staging")
    row.detail = None
    assert "\n>\n" not in rollouts.comment_text(row, "staging")
