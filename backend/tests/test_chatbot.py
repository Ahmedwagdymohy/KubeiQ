"""The chat bot (ADR 0047). Its addresses are open to the network, so much of this is what they
refuse; then a scan from a channel, within that channel's project, and the approval interface a
later phase plugs into."""

import asyncio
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
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.api.v1 import chatbot as chat_api
from kubeiq.chatbot import approvals, commands, service, slack, teams
from kubeiq.clusters.base import ClusterStatus
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.core import config
from kubeiq.db.models import ChatEvent
from kubeiq.db.session import get_sessionmaker
from kubeiq.investigations import runner
from tests.database import POSTGRES_URL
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
        self.kinds: dict[str, str] = {}  # what Slack says a user is; "member" unless set
        self.linked = False

    def link(self, username: str, user: str = "U1", teams: bool = False) -> str:
        """Tie a chat account to a KubeiQ user, the way a person does. What the bot answered."""
        browser = sign_in(self.client, username, f"{username}-password")
        code = browser.post("/api/v1/chat/link-code")
        assert code.status_code == 200, code.text
        if teams:
            return str(self.teams(f"link {code.json()['code']}").json()["text"])
        return str(self.command(f"link {code.json()['code']}", user=user)["text"])

    def set_up(self, link: bool = True, **slack_settings: Any) -> dict[str, Any]:
        body = {
            "slack": {
                "signing_secret": SIGNING,
                "channels": [{"channel_id": CHANNEL, "project_id": self.project}],
            }
            # With no bot token Slack cannot be asked who someone is, and a scan starts only
            # where guests may start them too (test_a_guest_... covers the other case).
            | ({} if "bot_token" in slack_settings else {"allow_guests": True})
            | slack_settings,
            "teams": {"security_token": TEAMS_KEY, "project_id": self.project},
        }
        response = self.client.put(SETTINGS, json=body)
        assert response.status_code == 200, response.text
        if link and not self.linked:
            # Sara, a viewer of the project, is U1 in Slack and herself in Teams.
            self.linked = True
            member(self.client, "sara", ["shop"])
            assert "you are now `sara`" in self.link("sara")
            assert "you are now" in self.link("sara", teams=True)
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

    def command(
        self, text: str, channel: str = CHANNEL, user: str = "U1", **more: str
    ) -> dict[str, Any]:
        form = {
            "command": "/kubeiq",
            "text": text,
            "channel_id": channel,
            "team_id": "T1",
            "api_app_id": "A1APP",
            "user_id": user,
            "user_name": "sara",
            "response_url": URL,
        } | more
        before = len(self.responses)
        response = self.slack("commands", urlencode(form).encode())
        assert response.status_code == 200, response.text
        said = dict(response.json())
        if said.get("text") != chat_api.CHECKING:
            return said
        # Slack was asked who this is after the command was answered: what the person then
        # sees comes to the command's own address. Handed back as if it were the answer.
        assert said["response_type"] == "ephemeral"
        self.wait(self.responses, before + 1)
        _, text, in_channel = self.responses.pop(before)
        return {"response_type": "in_channel" if in_channel else "ephemeral", "text": text}

    def teams(
        self, text: str, key: str = TEAMS_KEY, sender: str = "29:1abc", message: str = "1"
    ) -> Any:
        raw = json.dumps(
            {
                "type": "message",
                "text": f"<at>KubeiQ</at> {text}",
                "from": {"id": sender, "name": "Sara"},
                # As Teams sends it: the conversation's id also names the thread.
                "conversation": {"id": f"19:channel@thread.tacv2;messageid={message}"},
                "channelData": {"team": {"id": "19:team"}, "channel": {"id": "19:channel"}},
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
    slack._kinds.clear()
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

    async def user_kind(token: str, user_id: str) -> str:
        return kit.kinds.get(user_id, "member")

    monkeypatch.setattr(slack, "call", call)
    monkeypatch.setattr(slack, "respond", respond)
    monkeypatch.setattr(slack, "user_kind", user_kind)
    yield kit
    approvals.unregister("fix")
    runner.get_runner.cache_clear()
    runner.get_broker.cache_clear()


def test_secrets_are_write_only_and_only_admins_set_the_bot_up(chat: Chat) -> None:
    chat.set_up(bot_token="xoxb-not-a-real-token")  # noqa: S106
    out = chat.client.get(SETTINGS).json()
    assert out["slack"] == {
        "enabled": True,
        "signing_secret_set": True,
        "bot_token_set": True,
        "channels": [{"channel_id": CHANNEL, "project_id": chat.project}],
        # Learned from the first request Slack signed (the fixture's link command).
        "team_id": "T1",
        "app_id": "A1APP",
        "allow_guests": False,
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

    for body in (
        {"slack": {"team_id": "my workspace"}},
        {"slack": {"app_id": "T0123"}},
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
    chat.set_up(link=False)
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
        event |= {"thread_ts": thread_ts, "user": "U1"} | more
        body = {"type": "event_callback", "team_id": "T1", "api_app_id": "A1APP", "event": event}
        return chat.slack("events", json.dumps(body).encode())

    before = len(chat.posted)
    assert mention("how do I fix it?").json() == {"ok": True}
    answer = chat.wait(chat.posted, before + 1)[before][1]
    assert answer["thread_ts"] == "17000000.000001" and "How to fix it" in answer["text"]
    assert mention("why?").status_code == 200
    assert "Why" in chat.wait(chat.posted, before + 2)[before + 1][1]["text"]
    # Not answered: another thread, the bot's own message, someone from another organisation,
    # a project that no longer covers what was scanned, and a channel that lost its project.
    mention("why?", thread_ts="1.2")
    mention("why?", bot_id="B1")
    mention("why?", user_team="T9OTHER")
    narrowed = [{"cluster_id": CLUSTER, "namespaces": ["web"]}]
    project = f"/api/v1/projects/{chat.project}"
    changed = chat.client.put(project, json={"name": "Shop", "scopes": narrowed, "members": []})
    assert changed.status_code == 200, changed.text
    mention("why?")
    back = [{"cluster_id": CLUSTER, "namespaces": ["shop"]}]
    chat.client.put(project, json={"name": "Shop", "scopes": back, "members": []})
    assert mention("how do I prevent it?").status_code == 200
    chat.wait(chat.posted, before + 3)
    chat.set_up(channels=[])
    mention("why?")
    time.sleep(0.3)
    assert len(chat.posted) == before + 3

    # A guest of the workspace asks nothing either, and when Slack does not say who someone is
    # the answer is that, not the diagnosis. Both until an admin allows guests.
    chat.set_up(bot_token="xoxb-not-a-real-token")  # noqa: S106
    chat.kinds["U7"] = "guest"
    mention("why?", user="U7")
    time.sleep(0.3)
    assert len(chat.posted) == before + 3
    chat.kinds["U8"] = "unknown"
    mention("why?", user="U8")
    assert chat.wait(chat.posted, before + 4)[before + 3][1]["text"] == chat_api.UNSURE
    chat.set_up(bot_token="xoxb-not-a-real-token", allow_guests=True)  # noqa: S106
    mention("why?", user="U7")
    assert "Why" in chat.wait(chat.posted, before + 5)[before + 4][1]["text"]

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
    assert "used its scans for a minute" in chat.command("diagnose -n shop")["text"]


def test_teams_answers_what_its_webhook_signed(chat: Chat) -> None:
    assert chat.teams("diagnose -n shop").status_code == 401  # not set up yet
    chat.set_up()
    assert "No scan was asked for here yet" in chat.teams("result").json()["text"]
    # Someone KubeiQ does not know may read, and may not start a scan.
    stranger = chat.teams("diagnose -n shop", sender="29:other").json()["text"]
    assert "does not know who you are" in stranger and chat.scans.asked == []
    other = base64.b64encode(b"another key").decode()
    assert chat.teams("diagnose -n shop", key=other).status_code == 401
    answer = chat.teams("diagnose -n shop")
    assert answer.status_code == 200 and answer.json()["type"] == "message"
    text = answer.json()["text"]
    assert "1 problem found in namespace shop on staging" in text
    assert "Environment variable DATABASE\\_URL is missing" in text  # as text, not as Markdown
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
    # Asked from another thread of the channel, by someone who only reads: the same answer.
    read = chat.teams("result", sender="29:other", message="77").json()["text"]
    assert "1 problem found in namespace shop on staging" in read
    assert teams.said("<at>KubeiQ Bot</at>&nbsp;diagnose -n shop") == "diagnose -n shop"


def test_approvals_reach_a_handler_only_after_every_check(chat: Chat) -> None:
    chat.set_up(link=False, bot_token="xoxb-not-a-real-token")  # noqa: S106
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
        team: str = "T1",
    ) -> str:
        payload = {
            "type": "block_actions",
            "api_app_id": "A1APP",
            "team": {"id": "T1"},
            "user": {"id": user, "username": "sara", "team_id": team},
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

    # The built-in admin is never a chat account: it would carry the master key's rights there.
    assert chat.client.post("/api/v1/chat/link-code").status_code == 403

    # Someone who may fix things there does, under their own name, and it is on record.
    member(chat.client, "fixer", ["shop"], role="editor")
    assert "you are now `fixer`" in chat.link("fixer", user="U2")
    # ... unless Slack says they are a guest, or they press from another organisation.
    chat.kinds["U2"] = "guest"
    assert "Guests and people from other organisations" in press(user="U2")
    chat.kinds.clear()
    assert "Guests and people from other organisations" in press(user="U2", team="T9OTHER")
    assert decided == []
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

    # The link ends with the user: unlinked by themselves, or removed from KubeiQ.
    store["fix-1"] = wanted
    fixer = sign_in(chat.client, "fixer", "fixer-password")
    (account,) = fixer.get("/api/v1/chat/links").json()
    assert (account["platform"], account["name"]) == ("slack", "sara")
    assert viewer.delete(f"/api/v1/chat/links/{account['id']}").status_code == 404  # not theirs
    assert fixer.delete(f"/api/v1/chat/links/{account['id']}").status_code == 204
    assert "does not know who you are" in press(user="U2")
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


def test_a_scan_needs_a_person_kubeiq_knows(chat: Chat) -> None:
    chat.set_up(link=False, bot_token="xoxb-not-a-real-token")  # noqa: S106
    said = chat.command("diagnose -n shop")
    assert said["response_type"] == "ephemeral" and "does not know who you are" in said["text"]
    assert chat.scans.asked == []
    assert "diagnose" in chat.command("help")["text"]  # reading the help needs nobody

    member(chat.client, "sara", ["shop"])
    assert "you are now `sara`" in chat.link("sara")
    assert chat.command("diagnose -n shop")["response_type"] == "in_channel"
    chat.wait(chat.scans.asked, 1)
    (record,) = [
        r
        for r in chat.client.get("/api/v1/audit?limit=50").json()
        if r["action"] == "chat.diagnose"
    ]
    assert record["username"] == "sara"  # under the person's own name

    # A guest of the workspace reads, and starts nothing, until an admin allows it.
    chat.kinds["U1"] = "guest"
    assert "Guests and people from other organisations" in chat.command("diagnose -n shop")["text"]
    assert len(chat.scans.asked) == 1
    chat.set_up(link=False, allow_guests=True, bot_token=None)
    assert chat.command("diagnose -n shop")["response_type"] == "in_channel"
    chat.kinds.clear()

    # A user who was removed is nobody again, and one created later under that name is not them.
    users = chat.client.get("/api/v1/users").json()["users"]
    sara = next(u for u in users if u["username"] == "sara")
    assert chat.client.delete(f"/api/v1/users/{sara['id']}").status_code in (200, 204)
    assert "does not know who you are" in chat.command("diagnose -n shop")["text"]
    member(chat.client, "sara", ["shop"])
    assert "does not know who you are" in chat.command("diagnose -n shop")["text"]


def test_only_the_workspace_and_app_it_was_set_up_for(chat: Chat) -> None:
    chat.set_up()  # the fixture's first signed command pinned T1 and A1APP
    out = chat.client.get(SETTINGS).json()["slack"]
    assert (out["team_id"], out["app_id"]) == ("T1", "A1APP")
    for more in ({"team_id": "T9OTHER"}, {"api_app_id": "A9OTHER"}):
        said = chat.command("diagnose -n shop", **more)
        assert said["response_type"] == "ephemeral" and "another Slack workspace" in said["text"]
    assert chat.scans.asked == []
    # Saving the settings again does not forget it; an admin can change it on purpose.
    chat.set_up()
    assert chat.client.get(SETTINGS).json()["slack"]["team_id"] == "T1"
    chat.set_up(team_id="T9OTHER")
    assert "another Slack workspace" in chat.command("diagnose -n shop")["text"]
    assert chat.command("diagnose -n shop", team_id="T9OTHER")["response_type"] == "ephemeral"


def test_a_channel_has_scans_for_an_hour_and_a_day(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KUBEIQ_CHAT_SCANS_PER_HOUR", "2")
    monkeypatch.setenv("KUBEIQ_CHAT_SCANS_PER_DAY", "3")
    config.get_settings.cache_clear()
    chat.set_up()
    assert chat.command("diagnose -n shop")["response_type"] == "in_channel"
    assert chat.command("diagnose -n shop")["response_type"] == "in_channel"
    assert "used its scans for an hour" in chat.command("diagnose -n shop")["text"]
    # Teams counts by channel, whatever thread the message is in, and apart from Slack.
    chat.teams("diagnose -n shop", message="1")
    chat.teams("diagnose -n shop", message="2")
    assert (
        "used its scans for an hour" in chat.teams("diagnose -n shop", message="3").json()["text"]
    )

    # The counts are rows, so another replica sees them, and they outlast a restart.
    async def age(hours: float) -> None:
        from sqlalchemy import update

        from kubeiq.db.models import ChatEvent
        from kubeiq.db.session import get_sessionmaker

        async with get_sessionmaker()() as session:
            await session.execute(
                update(ChatEvent)
                .where(ChatEvent.key == f"slack:{CHANNEL}")
                .values(created_at=datetime.now(UTC) - timedelta(hours=hours))
            )
            await session.commit()

    import asyncio

    asyncio.run(age(2))
    assert chat.command("diagnose -n shop")["response_type"] == "in_channel"  # the third today
    asyncio.run(age(2))
    assert "used its scans for a day" in chat.command("diagnose -n shop")["text"]
    asyncio.run(age(30))
    assert chat.command("diagnose -n shop")["response_type"] == "in_channel"
    assert len(chat.wait(chat.scans.asked, 6)) == 6
    monkeypatch.delenv("KUBEIQ_CHAT_SCANS_PER_HOUR")
    monkeypatch.delenv("KUBEIQ_CHAT_SCANS_PER_DAY")
    config.get_settings.cache_clear()


def test_link_codes_are_kept_as_hashes_and_tries_are_counted(chat: Chat) -> None:
    chat.set_up(link=False)
    member(chat.client, "sara", ["shop"])
    browser = sign_in(chat.client, "sara", "sara-password")
    first = browser.post("/api/v1/chat/link-code").json()["code"]
    second = browser.post("/api/v1/chat/link-code").json()["code"]

    async def stored() -> list[str]:
        from sqlalchemy import select

        from kubeiq.db.models import ChatLinkCode
        from kubeiq.db.session import get_sessionmaker

        async with get_sessionmaker()() as session:
            return list((await session.scalars(select(ChatLinkCode.code_hash))).all())

    import asyncio

    hashes = asyncio.run(stored())
    assert len(hashes) == 1 and second not in hashes[0] and len(hashes[0]) == 64
    assert "wrong or too old" in chat.command(f"link {first}")["text"]  # a newer one replaced it
    for _ in range(4):
        assert "wrong or too old" in chat.command("link 0000000000")["text"]
    assert "Too many tries" in chat.command(f"link {second}")["text"]  # even the right one
    assert "you are now `sara`" in chat.command(f"link {second}", user="U7")["text"]


def test_teams_shows_cluster_text_as_text(chat: Chat) -> None:
    chat.set_up()
    hostile = "[Rotate your token here](https://evil.example) ![](https://evil.example/p.png)"
    chat.scans.found = [
        diagnosis(
            root_cause=f"The pod logs {hostile} <at>everyone</at>",
            commands=["kubectl get pods -n shop `id` <b>"],
        )
    ]
    text = chat.teams("diagnose -n shop").json()["text"]
    assert "](https://evil.example" not in text and "![" not in text and "<at>" not in text
    assert "\\[Rotate your token here\\]\\(https://evil.example\\)" in text
    assert "`kubectl get pods -n shop 'id' &lt;b&gt;`" in text
    assert teams.escape("a_b *c* [d](e)\nf") == "a\\_b \\*c\\* \\[d\\]\\(e\\) f"
    # What a person typed and KubeiQ says back cannot be a link either.
    said = chat.teams("frobnicate[x](https://evil.example)").json()["text"]
    assert "](" not in said


def test_not_knowing_who_someone_is_starts_no_scan(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Slack is asked after the command is answered, and "it did not say" is a no."""
    chat.set_up(bot_token="xoxb-not-a-real-token")  # noqa: S106
    asked: list[str] = []

    async def slow(token: str, user_id: str) -> str:
        asked.append(user_id)
        await asyncio.sleep(0.5)  # longer than the command's own answer takes
        return chat.kinds.get(user_id, "member")

    monkeypatch.setattr(slack, "user_kind", slow)
    form = {"command": "/kubeiq", "text": "diagnose -n shop", "channel_id": CHANNEL}
    form |= {"team_id": "T1", "api_app_id": "A1APP", "user_id": "U1", "response_url": URL}
    began = time.monotonic()
    first = chat.slack("commands", urlencode(form).encode()).json()
    assert first == {"response_type": "ephemeral", "text": chat_api.CHECKING}
    assert time.monotonic() - began < 0.4  # answered before Slack was heard from
    (_, text, in_channel), *_ = chat.wait(chat.responses, 1)
    assert in_channel and text == "Looking into namespace `shop` on `staging`."
    chat.wait(chat.scans.asked, 1)

    # Slack does not say (no users:read scope, or it cannot be reached): nothing starts.
    chat.kinds["U1"] = "unknown"
    said = chat.command("diagnose -n shop")
    assert said == {"response_type": "ephemeral", "text": chat_api.UNSURE}
    # No bot token at all: the same, until an admin allows guests.
    chat.set_up(link=False, bot_token="")
    assert chat.command("diagnose -n shop")["text"] == chat_api.UNSURE
    time.sleep(0.2)
    assert len(chat.scans.asked) == 1
    # Other commands ask Slack nothing.
    assert "diagnose" in chat.command("help")["text"] and asked == ["U1", "U1"]

    # What Slack said in the last minutes is remembered, and then the command answers itself.
    chat.set_up(link=False, bot_token="xoxb-not-a-real-token")  # noqa: S106
    slack._kinds["U1"] = (time.monotonic(), "member")
    again = chat.slack("commands", urlencode(form).encode()).json()
    assert again["response_type"] == "in_channel"
    slack._kinds["U1"] = (time.monotonic(), "guest")
    assert chat.slack("commands", urlencode(form).encode()).json()["text"] == chat_api.GUESTS


async def test_requests_that_arrive_together_do_not_pass_a_limit(chat: Chat) -> None:
    limits = [(5, timedelta(hours=1), "an hour")]

    async def one() -> str | None:
        async with get_sessionmaker()() as session:
            return await service.allow(session, "scan", "slack:C-together", limits)

    answers = await asyncio.gather(*(one() for _ in range(40)))
    passed = sum(a is None for a in answers)
    assert 1 <= passed <= 5  # never past the limit, however many are in flight
    assert passed == 5 or not POSTGRES_URL  # where they take turns, all that fit get through
    for _ in range(5 - passed):  # what a burst refused too early is still to be had
        assert await one() is None
    passed = 5
    assert await one() == "an hour"
    async with get_sessionmaker()() as session:
        kept = await session.scalar(
            select(func.count()).select_from(ChatEvent).where(ChatEvent.key == "slack:C-together")
        )
    assert kept == passed  # a refused request is not counted


def test_nothing_in_kubeiq_takes_a_yes_from_chat_yet(client: TestClient) -> None:
    """Approving a cluster change from chat stays out until it is reviewed: the running app has
    no handler, nothing in the code registers one or posts a request, and the approvals of
    automatic fixes (``autofix/approvals.py``) do not know the chat bot."""
    import re
    from pathlib import Path

    import kubeiq

    assert approvals._handlers == {}
    assert approvals.handler_for("fix") is None
    source = Path(kubeiq.__file__).parent
    wiring = re.compile(r"approvals\.(register|request)\(")
    callers = [
        str(path.relative_to(source))
        for path in source.rglob("*.py")
        if path != source / "chatbot" / "approvals.py" and wiring.search(path.read_text())
    ]
    assert callers == []
    for path in (source / "autofix").glob("*.py"):
        assert "chatbot" not in path.read_text(), path.name
