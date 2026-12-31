"""The bot's settings and what it remembers: which thread is about which investigation, and
which chat account is which KubeiQ user."""

import secrets
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth.access import Access, Grant
from kubeiq.chatbot.models import (
    BotIn,
    BotOut,
    ChannelLink,
    ChatActor,
    LinkCode,
    Platform,
    SlackOut,
    TeamsOut,
)
from kubeiq.core.config import get_settings
from kubeiq.db.models import DEFAULT_ORG, ChatIdentity, ChatThread, Project
from kubeiq.settings import repository
from kubeiq.settings.crypto import SecretError, decrypt, encrypt

KEY = "chatbot"
CODE_SECONDS = 600
LAST = "last"  # the thread id of "the scan this conversation asked for last"
_SECRETS = {"slack": ("signing_secret", "bot_token"), "teams": ("security_token",)}
# One-time codes that tie a chat account to the signed-in user who asked for one. Kept in this
# process: a code is typed within minutes, and a restart only means asking for another.
_codes: dict[str, tuple[str, float]] = {}


async def load(session: AsyncSession) -> dict[str, Any]:
    value = await repository.get_value(session, KEY) or {}
    return {"slack": dict(value.get("slack") or {}), "teams": dict(value.get("teams") or {})}


def view(doc: dict[str, Any]) -> BotOut:
    slack, teams = doc["slack"], doc["teams"]
    base = (get_settings().app_url or "").rstrip("/")
    return BotOut(
        slack=SlackOut(
            enabled=bool(slack.get("enabled", True)),
            signing_secret_set=bool(slack.get("signing_secret")),
            bot_token_set=bool(slack.get("bot_token")),
            channels=[ChannelLink.model_validate(c) for c in slack.get("channels") or []],
        ),
        teams=TeamsOut(
            enabled=bool(teams.get("enabled", True)),
            security_token_set=bool(teams.get("security_token")),
            project_id=teams.get("project_id"),
        ),
        address=f"{base}/api/v1/chat" if base else None,
    )


async def save(session: AsyncSession, body: BotIn) -> dict[str, Any]:
    doc = await load(session)
    given = {"slack": body.slack.model_dump(), "teams": body.teams.model_dump()}
    for part, names in _SECRETS.items():
        for name in names:
            value = given[part].pop(name)
            if value is None:
                continue  # keep what is saved
            if value.strip():
                doc[part][name] = encrypt(value.strip())
            else:
                doc[part].pop(name, None)
        doc[part] |= given[part]
    await repository.put_value(session, KEY, doc)
    await session.commit()
    return doc


def secret(doc: dict[str, Any], part: Platform, name: str) -> str | None:
    """A saved secret in the clear, or None when there is none or it cannot be read any more."""
    stored = doc[part].get(name)
    if not stored or not doc[part].get("enabled", True):
        return None
    try:
        return decrypt(stored)
    except SecretError:
        return None


# --- What a channel may see --------------------------------------------------------------------


def project_of(doc: dict[str, Any], platform: Platform, channel_id: str) -> str | None:
    if platform == "teams":
        value = doc["teams"].get("project_id")
        return str(value) if value else None
    for link in doc["slack"].get("channels") or []:
        if link.get("channel_id") == channel_id:
            return str(link["project_id"])
    return None


async def access_of(session: AsyncSession, project_id: str) -> tuple[str, Access] | None:
    """(the project's name, what a viewer of it may do). None when the project is gone."""
    project = await session.get(Project, project_id)
    if project is None or project.org_id != DEFAULT_ORG:
        return None
    grants = tuple(
        Grant(
            cluster_id=str(scope["cluster_id"]),
            namespaces=frozenset(scope.get("namespaces") or []) or None,
            role="viewer",
        )
        for scope in project.scopes or []
        if scope.get("cluster_id")
    )
    return project.name, Access(grants=grants)


async def channels_for(
    session: AsyncSession, doc: dict[str, Any], cluster_id: str, namespace: str | None
) -> list[str]:
    """Slack channels whose project covers this cluster and namespace."""
    found = []
    for link in doc["slack"].get("channels") or []:
        scoped = await access_of(session, str(link.get("project_id")))
        if scoped and scoped[1].can("read", cluster_id, namespace):
            found.append(str(link["channel_id"]))
    return found


# --- Threads -----------------------------------------------------------------------------------


async def remember_thread(
    session: AsyncSession,
    platform: Platform,
    channel_id: str,
    thread_id: str,
    investigation_id: str,
    project_id: str,
    focus: str | None = None,
) -> None:
    """Which investigation a thread is about. Said again for the same thread, the new one
    takes its place (Teams has one place per conversation: ``LAST``)."""
    row = await thread(session, platform, channel_id, thread_id)
    if row is None:
        row = ChatThread(platform=platform, channel_id=channel_id, thread_id=thread_id)
        session.add(row)
    row.investigation_id, row.project_id, row.focus = investigation_id, project_id, focus
    await session.commit()


async def thread(
    session: AsyncSession, platform: Platform, channel_id: str, thread_id: str
) -> ChatThread | None:
    found = await session.scalars(
        select(ChatThread).where(
            ChatThread.org_id == DEFAULT_ORG,
            ChatThread.platform == platform,
            ChatThread.channel_id == channel_id,
            ChatThread.thread_id == thread_id,
        )
    )
    return found.first()


# --- Who is who --------------------------------------------------------------------------------


def new_code(username: str) -> LinkCode:
    now = time.monotonic()
    for old in [c for c, (_, until) in _codes.items() if until < now]:
        del _codes[old]
    code = secrets.token_hex(4)
    _codes[code] = (username, now + CODE_SECONDS)
    return LinkCode(code=code, command=f"/kubeiq link {code}", expires_in_seconds=CODE_SECONDS)


async def link(session: AsyncSession, actor: ChatActor, code: str) -> str | None:
    """Tie the chat account to the user who made ``code``. The user's name, or None when the
    code is wrong, used or too old."""
    username, until = _codes.pop(code.strip().lower(), ("", 0.0))
    if not username or until < time.monotonic():
        return None
    row = await _identity(session, actor)
    if row is None:
        row = ChatIdentity(platform=actor.platform, team_id=actor.team_id, user_id=actor.user_id)
        session.add(row)
    row.username = username
    await session.commit()
    return username


async def _identity(session: AsyncSession, actor: ChatActor) -> ChatIdentity | None:
    found = await session.scalars(
        select(ChatIdentity).where(
            ChatIdentity.org_id == DEFAULT_ORG,
            ChatIdentity.platform == actor.platform,
            ChatIdentity.team_id == actor.team_id,
            ChatIdentity.user_id == actor.user_id,
        )
    )
    return found.first()


async def who(session: AsyncSession, actor: ChatActor) -> ChatActor:
    """The actor with the KubeiQ user they linked, when they did."""
    row = await _identity(session, actor)
    return actor.model_copy(update={"username": row.username if row else None})
