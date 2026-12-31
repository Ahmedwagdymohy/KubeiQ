"""The chat bot (ADR 0047): the addresses Slack and Teams post to, which nothing opens but their
own signature, and the bot's settings (admins)."""

import asyncio
import json
import re
import time
from datetime import UTC, datetime
from typing import Annotated, Any
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, HTTPException, Request, status
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository as audit
from kubeiq.auth.access import Access
from kubeiq.auth.deps import (
    AdminUser,
    CurrentUser,
    principal_for,
    require_admin,
)
from kubeiq.chatbot import approvals, commands, service, slack, teams
from kubeiq.chatbot.models import BotIn, BotOut, ChatActor, LinkCode, LinkedAccount
from kubeiq.core.bodies import read_limited
from kubeiq.core.config import get_settings
from kubeiq.db.models import Project
from kubeiq.db.session import get_session, get_sessionmaker
from kubeiq.investigations import repository as investigations

public = APIRouter(prefix="/chat", tags=["chat"])
router = APIRouter(prefix="/chat", tags=["chat"])
admin = APIRouter(prefix="/settings/chat-bot", tags=["chat"], dependencies=[Depends(require_admin)])

Session = Annotated[AsyncSession, Depends(get_session)]

MAX_BODY = 64 * 1024
BODY_SECONDS = 5
TEAMS_WAIT = 3.0  # Teams shows what is answered within about 5 seconds, and nothing later
_MENTION = re.compile(r"<@[A-Z0-9]{1,24}>")
_tasks: set[asyncio.Task[None]] = set()
OTHER_WORKSPACE = "This KubeiQ listens to another Slack workspace or app."
NOT_LINKED = (
    "KubeiQ does not know who you are yet. In KubeiQ open Settings, Account, select "
    "Link a Chat Account, and send the command it shows. Results posted here can be read "
    "without it."
)
CHECKING = "Checking with Slack that you may start scans here."
# Not knowing is a no: a guest is not let through because Slack was slow or a scope is missing.
UNSURE = (
    "KubeiQ could not check with Slack whether you are a member of this workspace, so nothing "
    "was started. Try again. If it keeps happening, a KubeiQ admin gives the bot a token with "
    "the `users:read` scope, or allows guests, under Settings, Chat Bot."
)
GUESTS = (
    "Guests and people from other organisations can read results here, but not start scans or "
    "decide on requests. A KubeiQ admin can allow it under Settings, Chat Bot."
)


def _later(work: Any) -> None:
    task = asyncio.create_task(work)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def _refuse() -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, "The signature is missing or wrong")


async def _body(request: Request) -> bytes:
    try:
        raw = await read_limited(request, MAX_BODY, BODY_SECONDS)
    except TimeoutError as exc:
        raise HTTPException(status.HTTP_408_REQUEST_TIMEOUT, "The body took too long") from exc
    if raw is None:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "The body is too large")
    return raw


async def _from_slack(request: Request, session: AsyncSession) -> tuple[bytes, dict[str, Any]]:
    """The body of a request Slack signed, and the bot's settings. 401 for anything else, the
    same whether the bot is set up or not."""
    raw = await _body(request)
    doc = await service.load(session)
    secret = service.secret(doc, "slack", "signing_secret")
    headers = request.headers
    stamp, signature = headers.get("x-slack-request-timestamp"), headers.get("x-slack-signature")
    if secret is None or not slack.signed(secret, raw, stamp, signature, time.time()):
        raise _refuse()
    return raw, doc


async def _kind(doc: dict[str, Any], actor: ChatActor) -> str:
    """ "member", "guest" (a guest, or someone from another organisation, who may only read
    here) or "unknown" when Slack did not say. Asks Slack: never call it before answering Slack,
    which waits three seconds."""
    if doc["slack"].get("allow_guests"):
        return "member"
    if actor.outsider:
        return "guest"
    token = service.secret(doc, "slack", "bot_token")
    return await slack.user_kind(token, actor.user_id) if token else "unknown"


def _field(form: dict[str, list[str]], name: str, limit: int = 300) -> str:
    return (form.get(name) or [""])[0][:limit]


def _only_you(text: str) -> dict[str, str]:
    return {"response_type": "ephemeral", "text": text}


def _name(actor: ChatActor) -> str:
    return actor.username or f"{actor.platform}:{actor.name or actor.user_id}"[:254]


async def _run(
    session: AsyncSession,
    actor: ChatActor,
    text: str,
    access: Access,
    channel: str,
    outsider: bool = False,
) -> commands.Started | str:
    """One command from either chat tool. A string is the whole answer."""
    command = commands.parse(text)
    if command.verb == "result":
        return "The result is posted here when the scan ends."
    if command.verb == "help":
        return f"{command.problem}\n{commands.HELP}" if command.problem else commands.HELP
    if command.verb == "link":
        if command.problem or not command.code:
            return command.problem or "Use the code KubeiQ showed."
        account = f"{actor.platform}:{actor.team_id}:{actor.user_id}"
        if await service.allow(session, "link", account, service.LINK_TRIES):
            return "Too many tries. Wait a few minutes and make a new code."
        username = await service.link(session, actor, command.code)
        if username is None:
            return "That code is wrong or too old. Make a new one in KubeiQ under Settings."
        await audit.record(
            session, username, "chat.link", target=actor.platform, detail=f"Account {actor.name}"
        )
        return f"Done. In {actor.platform.title()} you are now `{username}` in KubeiQ."
    # Starting a scan is work on the cluster and may cost AI tokens: only a person KubeiQ knows.
    if command.problem:
        return command.problem
    if outsider:
        return GUESTS
    actor = await service.who(session, actor)
    if actor.username is None:
        return NOT_LINKED
    started = await commands.start(session, command, access, f"{actor.platform}:{channel}")
    if isinstance(started, commands.Started):
        await audit.record(
            session,
            _name(actor),
            "chat.diagnose",
            target=started.workload or started.namespace or "all namespaces",
            cluster_id=started.cluster_id,
            namespace=started.namespace,
            detail=f"From {actor.platform.title()}",
        )
    return started


# --- Slack -------------------------------------------------------------------------------------


@public.post("/slack/commands")
async def slack_command(request: Request, session: Session) -> dict[str, str]:
    raw, doc = await _from_slack(request, session)
    form = parse_qs(raw.decode("utf-8", "replace"), max_num_fields=40)
    channel = _field(form, "channel_id", 24)
    actor = ChatActor(
        platform="slack",
        team_id=_field(form, "team_id", 64),
        user_id=_field(form, "user_id", 64),
        name=_field(form, "user_name", 80),
    )
    if not await service.pinned(session, doc, actor.team_id, _field(form, "api_app_id", 24)):
        return _only_you(OTHER_WORKSPACE)
    project_id = service.project_of(doc, "slack", channel)
    scoped = await service.access_of(session, project_id) if project_id else None
    if project_id is None or scoped is None:
        return _only_you(
            "This channel is not connected to a KubeiQ project. An admin adds it in KubeiQ under "
            f"Settings, Chat Bot. Its ID is `{slack.escape(commands.echo(channel, 24))}`."
        )
    text = _field(form, "text")
    url = _field(form, "response_url", 600)
    kind: str | None = "member"
    if commands.parse(text).verb == "diagnose" and not doc["slack"].get("allow_guests"):
        kind = slack.known_kind(actor.user_id)  # what Slack said lately; asks nobody
    if kind is None:
        # Slack waits three seconds for this answer, and asking it who this is can take longer:
        # answer now, ask in the task that starts the scan.
        _later(_checked_scan(doc, actor, text, scoped[1], channel, project_id, url))
        return _only_you(CHECKING)
    result = await _run(session, actor, text, scoped[1], channel, outsider=kind != "member")
    if isinstance(result, str):
        return _only_you(result)
    token = service.secret(doc, "slack", "bot_token")
    _later(_finish_slack(result, channel, project_id, url, token))
    return {"response_type": "in_channel", "text": result.said}


async def _checked_scan(
    doc: dict[str, Any],
    actor: ChatActor,
    text: str,
    access: Access,
    channel: str,
    project_id: str,
    url: str,
) -> None:
    """Ask Slack who this is, then start the scan they asked for. The answers go to the
    command's own address."""
    result: commands.Started | str
    try:
        kind = await _kind(doc, actor)
        if kind == "unknown":
            result = UNSURE
        else:
            async with get_sessionmaker()() as session:
                result = await _run(session, actor, text, access, channel, kind == "guest")
    except Exception as exc:
        logger.warning("A scan asked for in Slack could not be started: {}", type(exc).__name__)
        result = "KubeiQ could not start the scan. Try again."
    if isinstance(result, str):
        await slack.respond(url, result, in_channel=False)
        return
    await slack.respond(url, result.said, in_channel=True)
    token = service.secret(doc, "slack", "bot_token")
    await _finish_slack(result, channel, project_id, url, token)


async def _finish_slack(
    started: commands.Started, channel: str, project_id: str, url: str, token: str | None
) -> None:
    result = commands.result_of(started, await commands.wait(started.investigation_id))
    thread = await slack.post_result(token, channel, result) if token else None
    if thread is None:  # no bot token, or the bot is not in the channel
        await slack.respond(url, slack.result_text(result))
        return
    async with get_sessionmaker()() as session:
        await service.remember_thread(
            session, "slack", channel, thread, started.investigation_id, project_id
        )


@public.post("/slack/events")
async def slack_event(request: Request, session: Session) -> dict[str, Any]:
    raw, doc = await _from_slack(request, session)
    try:
        body = json.loads(raw)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Not JSON") from exc
    if not isinstance(body, dict):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Not an event")
    if body.get("type") == "url_verification":
        return {"challenge": str(body.get("challenge", ""))[:200]}
    event = body.get("event")
    if request.headers.get("x-slack-retry-num") or not isinstance(event, dict):
        return {"ok": True}  # Slack sends again when the first answer was slow
    team, app = str(body.get("team_id", ""))[:64], str(body.get("api_app_id", ""))[:24]
    if not await service.pinned(session, doc, team, app):
        return {"ok": True}
    channel, thread = str(event.get("channel", ""))[:24], str(event.get("thread_ts", ""))[:64]
    token = service.secret(doc, "slack", "bot_token")
    mine = event.get("type") == "app_mention" and not event.get("bot_id")
    if not (mine and channel and thread and token):
        return {"ok": True}
    row = await service.thread(session, "slack", channel, thread)
    # The channel must still be connected to the project the result was shown for.
    if row is None or service.project_of(doc, "slack", channel) != row.project_id:
        return {"ok": True}
    # A question may cost AI tokens: not from someone outside the organisation, unless allowed.
    from_elsewhere = str(event.get("user_team") or team) != team
    if from_elsewhere and not doc["slack"].get("allow_guests"):
        return {"ok": True}
    # The project must still cover what that investigation looked at.
    scoped = await service.access_of(session, row.project_id)
    looked_at = await investigations.get(session, row.investigation_id)
    if scoped is None or looked_at is None:
        return {"ok": True}
    if not scoped[1].can("read", looked_at.cluster_id, looked_at.namespace):
        return {"ok": True}
    if await service.allow(session, "question", f"slack:{channel}", service.question_limits()):
        return {"ok": True}
    question = _MENTION.sub(" ", str(event.get("text", ""))[:2000])
    # A guest of the workspace follows the same setting. Slack is asked after this answer.
    asker = None if doc["slack"].get("allow_guests") else str(event.get("user", ""))[:64]
    _later(_answer_slack(token, channel, thread, row.investigation_id, question, asker))
    return {"ok": True}


async def _answer_slack(
    token: str,
    channel: str,
    thread: str,
    investigation_id: str,
    question: str,
    asker: str | None = None,
) -> None:
    """``asker``: the user to ask Slack about first. None when guests may ask too."""
    if asker is not None:
        kind = await slack.user_kind(token, asker) if asker else "unknown"
        if kind == "unknown":
            await slack.post(token, channel, UNSURE, thread)
        if kind != "member":
            return
    part = await commands.answer(investigation_id, question)
    if part is not None:
        await slack.post(token, channel, slack.part_text(part), thread)


@public.post("/slack/actions")
async def slack_action(request: Request, session: Session) -> dict[str, Any]:
    """A press of Approve or Reject (chatbot/approvals.py)."""
    raw, doc = await _from_slack(request, session)
    form = parse_qs(raw.decode("utf-8", "replace"), max_num_fields=10)
    try:
        payload = json.loads((form.get("payload") or [""])[0])
        action = payload["actions"][0]
        name = {"kubeiq_approve": True, "kubeiq_reject": False}[action["action_id"]]
        value = json.loads(action["value"])
        kind, ident = str(value["kind"]), str(value["id"])
        team = str(payload["team"]["id"])[:64]
        actor = ChatActor(
            platform="slack",
            team_id=team,
            user_id=str(payload["user"]["id"])[:64],
            name=str(payload["user"].get("username") or payload["user"].get("name") or "")[:80],
            outsider=str(payload["user"].get("team_id") or team) != team,
        )
        channel = str(payload["channel"]["id"])[:24]
        url = str(payload.get("response_url", ""))[:600]
        app = str(payload.get("api_app_id", ""))[:24]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Not an action") from exc
    if not await service.pinned(session, doc, team, app):
        _later(slack.respond(url, OTHER_WORKSPACE, in_channel=False))
        return {}
    # Slack waits three seconds for this answer: the checks and the decision come after it.
    _later(_press(doc, actor, channel, kind, ident, name, url))
    return {}


async def _press(
    doc: dict[str, Any],
    actor: ChatActor,
    channel: str,
    kind: str,
    ident: str,
    approve: bool,
    url: str,
) -> None:
    try:
        who = await _kind(doc, actor)
        if who != "member":
            said = GUESTS if who == "guest" else UNSURE
        else:
            async with get_sessionmaker()() as session:
                said = await _decide(session, doc, actor, channel, kind, ident, approve)
    except Exception as exc:
        logger.warning("A decision made in Slack could not be taken: {}", type(exc).__name__)
        said = "KubeiQ could not record that. Try again, or decide in KubeiQ."
    await slack.respond(url, slack.escape(said), in_channel=said.startswith(("Approved", "Reject")))


async def _access_of_user(session: AsyncSession, username: str) -> Access | None:
    """What this KubeiQ user may do today. None when the user is gone."""
    if username == get_settings().admin_username:
        return None  # the built-in admin is never a chat account (see link_code)
    user = await audit.get_user_by_name(session, username)
    if user is None or audit.access_ended(user):
        return None
    return (await principal_for(session, user)).access


async def _decide(
    session: AsyncSession,
    doc: dict[str, Any],
    actor: ChatActor,
    channel: str,
    kind: str,
    ident: str,
    approve: bool,
) -> str:
    """Everything the bot checks before a handler hears of a decision. Returns what to say."""
    if not re.fullmatch(approvals.KIND, kind) or not re.fullmatch(approvals.ID, ident):
        return "That request cannot be read."
    found = approvals.handler_for(kind)
    if found is None:
        return "Nothing can be approved from chat in this KubeiQ."
    lookup, handler = found
    wanted = await lookup(session, ident)
    if wanted is None or wanted.kind != kind or wanted.id != ident:
        return "This request is no longer open."
    if wanted.expires_at <= datetime.now(UTC):
        return "This request expired. Ask again in KubeiQ."
    # Only from a channel that may see what the request is about.
    if channel not in await service.channels_for(session, doc, wanted.cluster_id, wanted.namespace):
        return "This channel may not decide on that."
    actor = await service.who(session, actor)
    if actor.username is None:
        return NOT_LINKED
    access = await _access_of_user(session, actor.username)
    allowed = access is not None and access.can(
        wanted.permission,  # type: ignore[arg-type]
        wanted.cluster_id,
        wanted.namespace,
    )
    word = "Approved" if approve else "Rejected"
    if not allowed:
        await audit.record(
            session,
            actor.username,
            "chat.approval",
            target=f"{kind}:{ident}",
            cluster_id=wanted.cluster_id,
            namespace=wanted.namespace,
            detail=f"{word} in Slack, refused: not allowed to",
            ok=False,
        )
        return "Your projects in KubeiQ do not allow you to decide on that."
    decision = approvals.Decision(
        kind=kind, id=ident, approve=approve, actor=actor, at=datetime.now(UTC)
    )
    outcome = await handler(session, decision)
    await audit.record(
        session,
        actor.username,
        "chat.approval",
        target=f"{kind}:{ident}",
        cluster_id=wanted.cluster_id,
        namespace=wanted.namespace,
        detail=f"{word} in Slack. {outcome.message}"[:500],
        ok=outcome.ok,
    )
    return f"{word} by {actor.username}. {outcome.message}"


# --- Teams -------------------------------------------------------------------------------------


@public.post("/teams/messages")
async def teams_message(request: Request, session: Session) -> dict[str, str]:
    raw = await _body(request)
    doc = await service.load(session)
    token = service.secret(doc, "teams", "security_token")
    if token is None or not teams.signed(token, raw, request.headers.get("authorization")):
        raise _refuse()
    try:
        body = json.loads(raw)
        sender, place = body.get("from") or {}, body.get("conversation") or {}
        team = (body.get("channelData") or {}).get("team") or {}
        actor = ChatActor(
            platform="teams",
            team_id=str(team.get("id") or place.get("tenantId") or "teams")[:64],
            user_id=str(sender["id"])[:64],
            name=str(sender.get("name") or "")[:80],
        )
        text = str(body.get("text") or "")
        # The channel, or else the team: a conversation's own id also names the thread, and
        # limits per thread would be no limits.
        named = (body.get("channelData") or {}).get("channel") or {}
        channel = str(
            named.get("id") or team.get("id") or str(place.get("id") or "teams").split(";")[0]
        )[:64]
    except (ValueError, KeyError, AttributeError, TypeError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Not a message") from exc
    project_id = service.project_of(doc, "teams", channel)
    scoped = await service.access_of(session, project_id) if project_id else None
    if scoped is None:
        return teams.message("An admin has to choose this bot's project in KubeiQ first.")
    asked = teams.said(text)
    if commands.parse(asked).verb == "result":
        last = await service.thread(session, "teams", channel, service.LAST)
        if last is None or last.project_id != project_id:
            return teams.message("No scan was asked for here yet. Try **diagnose -n namespace**.")
        result: commands.Started | str = commands.Started(
            investigation_id=last.investigation_id,
            cluster_id="",
            namespace=None,
            workload=last.focus,
            said="The scan is still running. Ask for the **result** again in a moment.",
        )
    else:
        result = await _run(session, actor, asked, scoped[1], channel)
        if isinstance(result, commands.Started):
            await service.remember_thread(
                session,
                "teams",
                channel,
                service.LAST,
                result.investigation_id,
                str(project_id),
                result.workload,
            )
    if isinstance(result, str):
        return teams.message(teams.plain(result))
    row = await commands.wait(result.investigation_id, TEAMS_WAIT)
    # What the project covers today, not when the scan was asked for.
    if row is not None and not scoped[1].can("read", row.cluster_id, row.namespace):
        return teams.message("This team's project no longer covers what that scan looked at.")
    if row is None:
        link = commands.link_to(result.investigation_id)
        more = "Say **result** to me for the answer"
        more += f", or [open it in KubeiQ]({link})." if link else "."
        return teams.message(f"{teams.plain(result.said)} {more}")
    # The scan's own cluster and namespace: a "result" does not carry them.
    result.cluster_id, result.namespace = row.cluster_id, row.namespace
    found = commands.result_of(result, row)
    # Every word below came from the cluster or a model: shown as the characters it is.
    lines = [f"**{teams.escape(found.summary)}**"]
    for part in found.parts:
        lines.append(f"**{teams.escape(part.heading)}**")
        lines += [teams.escape(line) for line in part.lines]
        lines += [teams.code(command) for command in part.commands]
    if found.link:
        lines.append(f"[Open in KubeiQ]({found.link})")
    return teams.message("\n\n".join(lines)[:6000])


# --- Settings ----------------------------------------------------------------------------------


@admin.get("", response_model=BotOut)
async def get_bot(session: Session) -> BotOut:
    return service.view(await service.load(session))


@admin.put("", response_model=BotOut)
async def save_bot(body: BotIn, session: Session, user: AdminUser) -> BotOut:
    wanted = {c.project_id for c in body.slack.channels}
    if body.teams.project_id:
        wanted.add(body.teams.project_id)
    for project_id in wanted:
        if await session.get(Project, project_id) is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Choose an existing project")
    doc = await service.save(session, body)
    out = service.view(doc)
    detail = (
        f"Slack: {len(out.slack.channels)} channels"
        f"{', can post' if out.slack.bot_token_set else ''}"
        f"{'' if out.slack.enabled else ', off'}; "
        f"Teams: {'set up' if out.teams.security_token_set else 'not set up'}"
        f"{'' if out.teams.enabled else ', off'}"
    )
    await audit.record(session, user.username, "chat.settings", detail=detail)
    return out


@router.post("/link-code", response_model=LinkCode)
async def link_code(user: CurrentUser, session: Session) -> LinkCode:
    """A one-time code that ties the caller's chat account to them: sent as ``/kubeiq link``."""
    if user.token is not None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Sign in to KubeiQ to link an account")
    if user.username == get_settings().admin_username:
        # Whoever holds that chat account would hold the master key's rights in chat.
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "The built-in admin cannot be linked to a chat account. Sign in as your own user",
        )
    return await service.new_code(session, user.user_id, user.username)


@router.get("/links", response_model=list[LinkedAccount])
async def my_links(user: CurrentUser, session: Session) -> list[LinkedAccount]:
    """The caller's own linked chat accounts."""
    return await service.linked(session, user.user_id)


@router.delete("/links/{identity_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_link(identity_id: str, user: CurrentUser, session: Session) -> None:
    if user.token is not None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Sign in to KubeiQ to unlink an account")
    if not await service.unlink(session, user.user_id, identity_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such linked account")
    await audit.record(session, user.username, "chat.unlink")
