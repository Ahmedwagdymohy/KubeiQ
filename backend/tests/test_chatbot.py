"""The chat bot (ADR 0047). Its addresses are open to the network, so much of this is what they
refuse; then a scan from a channel, within that channel's project, and the approval interface a
later phase plugs into."""

import base64
import hashlib
import hmac
import json
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.chatbot import approvals, commands, service, slack, teams
from kubeiq.clusters.base import ClusterStatus
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.core import config
from kubeiq.investigations import runner
from tests.test_alert_intake import CLUSTER, Scans
from tests.test_api_tokens import member, new_token, sign_in, with_token
from tests.test_settings import KUBECONFIG
from tests.test_watch import diagnosis

SIGNING = "slack-signing-secret"
TEAMS_KEY = base64.b64encode(b"teams-security-token-0123456789").decode()
CHANNEL = "C0123ABCDEF"
SETTINGS = "/api/v1/settings/chat-bot"
URL = "https://hooks.slack.com/commands/T1/2/abc"


class Chat:
    def __init__(self, client: TestClient, scans: Scans, project: str) -> None:
        self.client, self.scans, self.project = client, scans, project
        self.posted: list[tuple[str, dict[str, Any]]] = []  # Web API calls
        self.responses: list[tuple[str, str, bool]] = []  # answers to response_url

    def set_up(self, **slack_settings: Any) -> dict[str, Any]:
        body = {
            "slack": {
                "signing_secret": SIGNING,
                "channels": [{"channel_id": CHANNEL, "project_id": self.project}],
            }
            | slack_settings,
            "teams": {"security_token": TEAMS_KEY, "project_id": self.project},
        }
        response = self.client.put(SETTINGS, json=body)
        assert response.status_code == 200, response.text
        return dict(response.json())

    def slack(self, path: str, raw: bytes, secret: str = SIGNING, at: float | None = None) -> Any:
        stamp = str(int(at if at is not None else time.time()))
        text = b"v0:" + stamp.encode() + b":" + raw
        signature = "v0=" + hmac.new(secret.encode(), text, hashlib.sha256).hexdigest()
        headers = {
            "Authorization": "",
            "X-Slack-Request-Timestamp": stamp,
            "X-Slack-Signature": signature,
        }
        return self.client.post(f"/api/v1/chat/slack/{path}", content=raw, headers=headers)

    def command(self, text: str, channel: str = CHANNEL, user: str = "U1") -> dict[str, Any]:
        form = {
            "command": "/kubeiq",
            "text": text,
            "channel_id": channel,
            "team_id": "T1",
            "user_id": user,
            "user_name": "sara",
            "response_url": URL,
        }
        response = self.slack("commands", urlencode(form).encode())
        assert response.status_code == 200, response.text
        return dict(response.json())

    def teams(self, text: str, key: str = TEAMS_KEY) -> Any:
        raw = json.dumps(
            {
                "type": "message",
                "text": f"<at>KubeiQ</at> {text}",
                "from": {"id": "29:1abc", "name": "Sara"},
                "conversation": {"id": "19:channel@thread.tacv2"},
                "channelData": {"team": {"id": "19:team"}},
            }
        ).encode()
        digest = hmac.new(base64.b64decode(key), raw, hashlib.sha256).digest()
        headers = {"Authorization": "HMAC " + base64.b64encode(digest).decode()}
        return self.client.post("/api/v1/chat/teams/messages", content=raw, headers=headers)

    def wait(self, what: list[Any], count: int) -> list[Any]:
        deadline = time.monotonic() + 10
        while len(what) < count and time.monotonic() < deadline:
            time.sleep(0.02)
        assert len(what) >= count, what
        return what


@pytest.fixture
def chat(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[Chat]:
    runner.get_runner.cache_clear()
    runner.get_broker.cache_clear()
    for limit in (commands.scans, commands.questions):
        limit._failures.clear()
    service._codes.clear()
    scans = Scans()
    monkeypatch.setattr(runner, "diagnose", scans)

    async def reachable(self: ClusterRegistry, cluster_id: str) -> ClusterStatus:
        return ClusterStatus(reachable=True, can_read=True)

    async def no_model(*_: Any) -> None:
        return None

    monkeypatch.setattr(ClusterRegistry, "check", reachable)
    monkeypatch.setattr(commands, "get_llm", no_model)
    monkeypatch.setenv("KUBEIQ_APP_URL", "https://kubeiq.example.com")
    config.get_settings.cache_clear()  # the app is up already: read the address again
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    scopes = [{"cluster_id": CLUSTER, "namespaces": ["shop"]}]
    created = client.post(
        "/api/v1/projects", json={"name": "Shop", "scopes": scopes, "members": []}
    )
    assert created.status_code == 201, created.text
    kit = Chat(client, scans, created.json()["id"])

    async def call(token: str, method: str, body: dict[str, Any]) -> dict[str, Any] | None:
        kit.posted.append((method, body))
        return {"ok": True, "ts": f"17000000.{len(kit.posted):06d}"}

    async def respond(url: str, text: str, in_channel: bool = True) -> bool:
        kit.responses.append((url, text, in_channel))
        return True

    monkeypatch.setattr(slack, "call", call)
    monkeypatch.setattr(slack, "respond", respond)
    yield kit
    approvals.unregister("fix")
    runner.get_runner.cache_clear()
    runner.get_broker.cache_clear()


def test_secrets_are_write_only_and_only_admins_set_the_bot_up(chat: Chat) -> None:
    out = chat.set_up(bot_token="xoxb-not-a-real-token")  # noqa: S106
    assert out["slack"] == {
        "enabled": True,
        "signing_secret_set": True,
        "bot_token_set": True,
        "channels": [{"channel_id": CHANNEL, "project_id": chat.project}],
    }
    text = json.dumps(out) + chat.client.get(SETTINGS).text
    assert SIGNING not in text and "xoxb" not in text and TEAMS_KEY not in text
    # None keeps a saved secret, "" removes it.
    kept = chat.client.put(SETTINGS, json={"slack": {"channels": []}, "teams": {}}).json()
    assert kept["slack"]["signing_secret_set"] and kept["teams"]["security_token_set"]
    gone = chat.client.put(SETTINGS, json={"slack": {"bot_token": ""}, "teams": {}}).json()
    assert not gone["slack"]["bot_token_set"] and gone["slack"]["signing_secret_set"]

    for body in (
        {"slack": {"channels": [{"channel_id": "general", "project_id": chat.project}]}},
        {"slack": {"channels": [{"channel_id": CHANNEL, "project_id": "no-such-project"}]}},
        {"slack": {"channels": [{"channel_id": CHANNEL, "project_id": chat.project}] * 2}},
        {"teams": {"project_id": "no-such-project"}},
    ):
        assert chat.client.put(SETTINGS, json=body).status_code == 422, body

    member(chat.client, "dev", ["shop"])
    dev = sign_in(chat.client, "dev", "dev-password")
    assert dev.get(SETTINGS).status_code == 403
    assert dev.put(SETTINGS, json={}).status_code == 403


def test_only_what_slack_signed_gets_in(chat: Chat) -> None:
    raw = urlencode({"text": "diagnose -n shop", "channel_id": CHANNEL}).encode()
    # Before the bot is set up, and with every kind of wrong signature after.
    assert chat.slack("commands", raw).status_code == 401
    chat.set_up()
    now = time.time()
    assert chat.slack("commands", raw, secret="another").status_code == 401  # noqa: S106
    assert chat.slack("commands", raw, at=now - 3600).status_code == 401  # a copy
    assert chat.slack("commands", raw, at=now + 3600).status_code == 401
    for path in ("commands", "events", "actions"):
        plain = chat.client.post(f"/api/v1/chat/slack/{path}", content=raw)
        assert plain.status_code == 401, path  # KubeiQ's own key opens none of them
    big = chat.slack("commands", b"x" * (70 * 1024))
    assert big.status_code == 413
    assert chat.scans.asked == []
    # Turned off: the saved secret opens nothing.
    chat.client.put(SETTINGS, json={"slack": {"enabled": False}, "teams": {}})
    assert chat.slack("commands", raw).status_code == 401

    assert slack.is_response_url(URL)
    for url in ("http://hooks.slack.com/x", "https://hooks.slack.com.evil.test/x", "https://x/"):
        assert not slack.is_response_url(url), url
    assert not slack.is_response_url("https://hooks.slack.com:8443/x")


def test_a_command_becomes_a_threaded_root_cause(chat: Chat) -> None:
    chat.set_up(bot_token="xoxb-not-a-real-token")  # noqa: S106
    said = chat.command("diagnose -n shop")
    assert said == {
        "response_type": "in_channel",
        "text": "Looking into namespace `shop` on `staging`.",
    }
    top, thread = chat.wait(chat.posted, 2)[:2]
    assert top[0] == "chat.postMessage" and top[1]["channel"] == CHANNEL
    assert "1 problem found in namespace shop on staging" in top[1]["text"]
    assert "https://kubeiq.example.com/doctor?id=" in top[1]["text"]
    assert thread[1]["thread_ts"] == "17000000.000001"
    for words in ("Deployment/shop/payment", "Root cause: Environment variable DATABASE_URL"):
        assert words in thread[1]["text"]
    assert "```kubectl" in thread[1]["text"] and "rules, no AI model" in thread[1]["text"]
    ((scope, _, _),) = chat.scans.asked
    assert (scope.cluster_id, scope.namespace) == (CLUSTER, "shop")
    actions = [r["action"] for r in chat.client.get("/api/v1/audit?limit=50").json()]
    assert "chat.diagnose" in actions

    # A question in that thread is answered from that investigation, with no model.
    def mention(text: str, thread_ts: str = "17000000.000001", **more: Any) -> Any:
        event = {"type": "app_mention", "channel": CHANNEL, "text": f"<@UBOT> {text}"}
        event |= {"thread_ts": thread_ts} | more
        body = {"type": "event_callback", "event": event}
        return chat.slack("events", json.dumps(body).encode())

    before = len(chat.posted)
    assert mention("how do I fix it?").json() == {"ok": True}
    answer = chat.wait(chat.posted, before + 1)[before][1]
    assert answer["thread_ts"] == "17000000.000001" and "How to fix it" in answer["text"]
    assert mention("why?").status_code == 200
    assert "Why" in chat.wait(chat.posted, before + 2)[before + 1][1]["text"]
    # Not answered: another thread, the bot's own message, and a channel that lost its project.
    mention("why?", thread_ts="1.2")
    mention("why?", bot_id="B1")
    chat.set_up(channels=[])
    mention("why?")
    time.sleep(0.3)
    assert len(chat.posted) == before + 2

    challenge = {"type": "url_verification", "challenge": "abc123"}
    assert chat.slack("events", json.dumps(challenge).encode()).json() == {"challenge": "abc123"}


def test_without_a_bot_token_the_answer_goes_to_the_command(chat: Chat) -> None:
    chat.set_up()
    chat.scans.found = [diagnosis(), diagnosis("Deployment/shop/web")]
    chat.command("diagnose deploy/web -n shop")
    ((url, text, in_channel),) = chat.wait(chat.responses, 1)
    assert url == URL and in_channel and chat.posted == []
    assert "1 problem found" in text and "Deployment/shop/web" in text
    assert "Deployment/shop/payment" not in text  # the workload asked about, not the namespace

    chat.scans.found = []
    chat.command("diagnose payment -n shop")
    assert "Nothing is wrong with payment" in chat.wait(chat.responses, 2)[1][1]
    # One bare word is the cluster when the project has one of that name, else the workload.
    assert chat.command("diagnose staging -n shop")["text"] == (
        "Looking into namespace `shop` on `staging`."
    )


def test_a_channel_sees_its_project_and_nothing_else(chat: Chat) -> None:
    chat.set_up()
    refused = [
        ("diagnose -n kube-system", "Namespace `kube-system` is not in this channel's project."),
        ("diagnose", "This channel's project covers some namespaces only"),
        ("diagnose -c other -n shop", "`other` is not a cluster of this channel's project."),
        ("diagnose -n Shop/../x", "That is not a namespace name."),
        ("diagnose deploy/web", "Say which namespace the workload is in"),
        ("diagnose nodes/web -n shop", "Name the workload as"),
        ("diagnose -n shop --force", "does not know the option"),
    ]
    for text, why in refused:
        said = chat.command(text)
        assert said["response_type"] == "ephemeral" and why in said["text"], (text, said)
    other = chat.command("diagnose -n shop", channel="C0999ZZZZZZ")
    assert "not connected to a KubeiQ project" in other["text"] and "C0999ZZZZZZ" in other["text"]
    assert chat.scans.asked == [] and chat.posted == [] and chat.responses == []
    assert "diagnose" in chat.command("help")["text"] and "diagnose" in chat.command("")["text"]
    assert "does not know `delete`" in chat.command("delete everything")["text"]

    # Text from Slack cannot become Slack markup in what KubeiQ says back.
    assert "<!channel>" not in chat.command("diagnose -n shop <!channel>")["text"]
    assert slack.escape("<!channel> & <@U1>") == "&lt;!channel&gt; &amp; &lt;@U1&gt;"
    part = commands.Part("a", ["<!here>"], ["echo ``` && rm"])
    assert "<!here>" not in slack.part_text(part) and slack.part_text(part).count("```") == 2

    # Six scans a minute per channel.
    for _ in range(6):
        chat.command("diagnose -n shop")
    assert "a lot of scans" in chat.command("diagnose -n shop")["text"]


def test_teams_answers_what_its_webhook_signed(chat: Chat) -> None:
    assert chat.teams("diagnose -n shop").status_code == 401  # not set up yet
    chat.set_up()
    assert "No scan was asked for here yet" in chat.teams("result").json()["text"]
    other = base64.b64encode(b"another key").decode()
    assert chat.teams("diagnose -n shop", key=other).status_code == 401
    answer = chat.teams("diagnose -n shop")
    assert answer.status_code == 200 and answer.json()["type"] == "message"
    text = answer.json()["text"]
    assert "1 problem found in namespace shop on staging" in text
    assert "Environment variable DATABASE_URL is missing" in text
    assert "namespace `kube-system` is not in" in chat.teams("diagnose -n kube-system").json()[
        "text"
    ].replace("Namespace", "namespace")
    assert "/kubeiq diagnose" in chat.teams("help").json()["text"]
    # A scan that takes longer than Teams waits: the start and the link.
    chat.scans.wait = 5
    slow = chat.teams("diagnose -n shop").json()["text"]
    assert "Looking into" in slow and "https://kubeiq.example.com/doctor?id=" in slow
    assert "still running" in chat.teams("result").json()["text"]
    chat.scans.wait = 0
    time.sleep(5.5)
    assert "1 problem found in namespace shop on staging" in chat.teams("result").json()["text"]
    assert teams.said("<at>KubeiQ Bot</at>&nbsp;diagnose -n shop") == "diagnose -n shop"


def test_approvals_reach_a_handler_only_after_every_check(chat: Chat) -> None:
    chat.set_up(bot_token="xoxb-not-a-real-token")  # noqa: S106
    decided: list[approvals.Decision] = []
    wanted = approvals.ApprovalRequest(
        kind="fix",
        id="fix-1",
        cluster_id=CLUSTER,
        namespace="shop",
        permission="fix",
        title="Set DATABASE_URL on payment",
        summary="<!channel> the fix KubeiQ proposes",
        command="kubectl set env deployment/payment DATABASE_URL=<database-url> -n shop",
        expires_at=datetime.now(UTC) + timedelta(minutes=30),
    )
    store = {"fix-1": wanted}

    async def lookup(session: AsyncSession, ident: str) -> approvals.ApprovalRequest | None:
        return store.get(ident)

    async def decide(session: AsyncSession, decision: approvals.Decision) -> approvals.Outcome:
        decided.append(decision)
        return approvals.Outcome(ok=True, message="Applied to payment")

    def press(
        action: str = "kubeiq_approve",
        ident: str = "fix-1",
        user: str = "U1",
        channel: str = CHANNEL,
        kind: str = "fix",
    ) -> str:
        payload = {
            "type": "block_actions",
            "team": {"id": "T1"},
            "user": {"id": user, "username": "sara"},
            "channel": {"id": channel},
            "response_url": URL,
            "actions": [{"action_id": action, "value": json.dumps({"kind": kind, "id": ident})}],
        }
        before = len(chat.responses)
        raw = urlencode({"payload": json.dumps(payload)}).encode()
        assert chat.slack("actions", raw).status_code == 200
        return str(chat.wait(chat.responses, before + 1)[before][1])

    assert "Nothing can be approved from chat" in press()  # no handler: this release
    approvals.register("fix", lookup, decide)
    with pytest.raises(ValueError, match="already handled"):
        approvals.register("fix", lookup, decide)

    # The request is posted with buttons that name it and nothing else.
    async def post() -> int:
        from kubeiq.db.session import get_sessionmaker

        async with get_sessionmaker()() as session:
            return await approvals.request(session, wanted)

    import asyncio

    assert asyncio.run(post()) == 1
    blocks = chat.posted[-1][1]["blocks"]
    assert "<!channel>" not in json.dumps(blocks)
    values = [json.loads(b["value"]) for b in blocks[1]["elements"]]
    assert values == [{"kind": "fix", "id": "fix-1"}] * 2

    assert "does not know who you are" in press()  # not linked
    assert "no longer open" in press(ident="fix-2")
    assert "cannot be read" in press(ident="../x")
    assert "may not decide" in press(channel="C0999ZZZZZZ")

    # A viewer of the project links their account, and still may not approve a fix.
    member(chat.client, "viewer", ["shop"])
    viewer = sign_in(chat.client, "viewer", "viewer-password")
    # A personal API token cannot make a code: it would let a token act as its user in chat.
    token = with_token(chat.client, new_token(viewer)["token"])
    assert token.post("/api/v1/chat/link-code").status_code == 403
    code = viewer.post("/api/v1/chat/link-code")
    assert code.status_code == 200 and code.json()["command"].startswith("/kubeiq link ")
    linked = chat.command(f"link {code.json()['code']}")
    assert "you are now `viewer`" in linked["text"]
    assert "wrong or too old" in chat.command(f"link {code.json()['code']}")["text"]  # once
    assert "do not allow you" in press()
    assert decided == []

    # An admin does, under their own name, and it is on record.
    code = chat.client.post("/api/v1/chat/link-code").json()["code"]
    assert "you are now" in chat.command(f"link {code}", user="U2")["text"]
    said = press(user="U2")
    assert said.startswith("Approved by ") and "Applied to payment" in said
    (decision,) = decided
    assert decision.approve and decision.actor.username and decision.actor.user_id == "U2"
    assert press("kubeiq_reject", user="U2").startswith("Rejected by ")
    records = [
        r
        for r in chat.client.get("/api/v1/audit?limit=100").json()
        if r["action"] == "chat.approval"
    ]
    assert len(records) == 3 and sum(1 for r in records if not r["ok"]) == 1

    store["fix-1"] = wanted.model_copy(update={"expires_at": datetime.now(UTC)})
    assert "expired" in press(user="U2")
    assert len(decided) == 2


def test_reading_a_command() -> None:
    read = commands.parse
    assert read("diagnose -n shop").namespace == "shop"
    assert read("diagnose prod deploy/api --namespace=shop").model_dump(exclude_none=True) == {
        "verb": "diagnose",
        "cluster": "prod",
        "namespace": "shop",
        "workload": "deploy/api",
    }
    assert read("diagnose api -n shop").workload == "api"
    assert read("diagnose -c prod -n shop").cluster == "prod"
    assert read("diagnose -n").problem and read("diagnose x/y/z -n shop").problem
    assert read("  HELP ").verb == "help" and read("link ab12cd34").code == "ab12cd34"
    assert read("link ../x").problem
    assert commands.short("upload:staging/staging") == "staging"
    assert commands.short("kubeconfig:kind-dev") == "kind-dev"
    part = commands.from_the_report(diagnosis(), "what should I check after?")
    assert part.heading in ("How to check that it worked", "Deployment/shop/payment")
