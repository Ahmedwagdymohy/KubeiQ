"""The bot's settings and what it remembers: which thread is about which investigation, which
chat account is which KubeiQ user, and how much each channel asked for lately. All of it is in
the database, so it is the same on every replica and after a restart."""

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository as users
from kubeiq.auth.access import Access, Grant
from kubeiq.chatbot.models import (
    BotIn,
    BotOut,
    ChannelLink,
    ChatActor,
    LinkCode,
    LinkedAccount,
    Platform,
    SlackOut,
    TeamsOut,
)
from kubeiq.core.config import get_settings
from kubeiq.db.models import (
    DEFAULT_ORG,
    ChatEvent,
    ChatIdentity,
    ChatLinkCode,
    ChatThread,
    Project,
    User,
)
from kubeiq.settings import repository
from kubeiq.settings.crypto import SecretError, decrypt, encrypt

KEY = "chatbot"
CODE_SECONDS = 600
LAST = "last"  # the thread id of "the scan this conversation asked for last"
THREADS_KEPT = timedelta(days=30)  # a result's thread can be asked about this long
EVENTS_KEPT = timedelta(days=2)  # the longest limit is a day
_SECRETS = {"slack": ("signing_secret", "bot_token"), "teams": ("security_token",)}
_PINS = ("team_id", "app_id")  # Slack: None keeps what is saved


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
            team_id=slack.get("team_id") or None,
            app_id=slack.get("app_id") or None,
            allow_guests=bool(slack.get("allow_guests", False)),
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
        if part == "slack":
            for name in _PINS:
                value = given[part].pop(name)
                if value is not None:
                    doc[part][name] = value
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


async def pinned(session: AsyncSession, doc: dict[str, Any], team_id: str, app_id: str) -> bool:
    """Is this request from the one Slack workspace and app this KubeiQ listens to? The first
    signed request decides which they are, unless an admin entered them."""
    slack = doc["slack"]
    learned = False
    for name, given in (("team_id", team_id), ("app_id", app_id)):
        if not given:
            continue
        if not slack.get(name):
            slack[name] = given
            learned = True
        elif slack[name] != given:
            return False
    if learned:
        fresh = await load(session)
        for name in _PINS:
            fresh["slack"].setdefault(name, slack.get(name))
            if not fresh["slack"][name]:
                fresh["slack"][name] = slack.get(name)
        await repository.put_value(session, KEY, fresh)
        await session.commit()
    return True


# --- How much was asked for ---------------------------------------------------------------------

Limits = list[tuple[int, timedelta, str]]  # (how many, in how long, how to say it)


async def allow(session: AsyncSession, kind: str, key: str, limits: Limits) -> str | None:
    """Count one more of ``kind`` for ``key``, unless a limit is used up: then the words for that
    limit ("an hour") and nothing is counted. Counted in the database, across replicas.

    The row is written first and then counted with the others, so a limit is never passed by
    requests in flight. On Postgres those of one key take turns: seeing each other before any is
    decided, a burst would be refused as a whole. SQLite has one writer; there a few of a burst
    may be refused that would just have fitted."""
    now = datetime.now(UTC)
    key = key[:160]
    mine = str(uuid.uuid4())
    turns = session.get_bind().dialect.name == "postgresql"
    if turns:  # until the commit below
        name = func.hashtextextended(f"chat:{kind}:{key}", 0)
        await session.execute(select(func.pg_advisory_xact_lock(name)))
    session.add(ChatEvent(id=mine, kind=kind, key=key, created_at=now))
    await (session.flush() if turns else session.commit())
    for most, window, words in sorted(limits, key=lambda limit: limit[1], reverse=True):
        place = await session.scalar(
            select(func.count())
            .select_from(ChatEvent)
            .where(
                ChatEvent.org_id == DEFAULT_ORG,
                ChatEvent.kind == kind,
                ChatEvent.key == key,
                ChatEvent.created_at >= now - window,
            )
        )
        if (place or 0) > most:
            await session.execute(delete(ChatEvent).where(ChatEvent.id == mine))
            await session.commit()
            return words
    await session.execute(delete(ChatEvent).where(ChatEvent.created_at < now - EVENTS_KEPT))
    await session.commit()
    return None


def scan_limits() -> Limits:
    settings = get_settings()
    return [
        (6, timedelta(minutes=1), "a minute"),
        (settings.chat_scans_per_hour, timedelta(hours=1), "an hour"),
        (settings.chat_scans_per_day, timedelta(days=1), "a day"),
    ]


def question_limits() -> Limits:
    settings = get_settings()
    return [
        (20, timedelta(minutes=1), "a minute"),
        (settings.chat_questions_per_hour, timedelta(hours=1), "an hour"),
        (settings.chat_questions_per_day, timedelta(days=1), "a day"),
    ]


LINK_TRIES: Limits = [(5, timedelta(minutes=5), "five minutes")]  # codes are short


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
    row.created_at = datetime.now(UTC)
    await session.execute(
        delete(ChatThread).where(ChatThread.created_at < datetime.now(UTC) - THREADS_KEPT)
    )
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


def _hashed(code: str) -> str:
    return hashlib.sha256(code.strip().lower().encode()).hexdigest()


async def new_code(session: AsyncSession, user_id: str, username: str) -> LinkCode:
    """A one-time code for this user. Only its hash is stored; older codes of theirs end."""
    now = datetime.now(UTC)
    await session.execute(
        delete(ChatLinkCode).where(
            (ChatLinkCode.expires_at < now) | (ChatLinkCode.kubeiq_user_id == user_id)
        )
    )
    code = secrets.token_hex(5)
    session.add(
        ChatLinkCode(
            code_hash=_hashed(code),
            kubeiq_user_id=user_id,
            username=username,
            expires_at=now + timedelta(seconds=CODE_SECONDS),
        )
    )
    await session.commit()
    return LinkCode(code=code, command=f"/kubeiq link {code}", expires_in_seconds=CODE_SECONDS)


async def link(session: AsyncSession, actor: ChatActor, code: str) -> str | None:
    """Tie the chat account to the user who made ``code``. The user's name, or None when the
    code is wrong, used or too old. A code works once, whichever replica takes it."""
    taken = await session.execute(
        delete(ChatLinkCode)
        .where(
            ChatLinkCode.org_id == DEFAULT_ORG,
            ChatLinkCode.code_hash == _hashed(code),
            ChatLinkCode.expires_at >= datetime.now(UTC),
        )
        .returning(ChatLinkCode.kubeiq_user_id, ChatLinkCode.username)
    )
    found = taken.first()
    if found is None:
        await session.commit()
        return None
    user_id, username = found
    row = await _identity(session, actor)
    if row is None:
        row = ChatIdentity(platform=actor.platform, team_id=actor.team_id, user_id=actor.user_id)
        session.add(row)
    row.username, row.kubeiq_user_id, row.name = username, user_id, actor.name[:80]
    row.created_at = datetime.now(UTC)
    await session.commit()
    return str(username)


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
    """The actor with the KubeiQ user they linked: only while that very user exists (the same
    id, not only the same name) and may still sign in."""
    row = await _identity(session, actor)
    username = None
    if row is not None and row.kubeiq_user_id:
        user = await session.get(User, row.kubeiq_user_id)
        if user is not None and user.username == row.username and not users.access_ended(user):
            username = user.username
    return actor.model_copy(update={"username": username})


async def linked(session: AsyncSession, user_id: str) -> list[LinkedAccount]:
    found = await session.scalars(
        select(ChatIdentity)
        .where(ChatIdentity.org_id == DEFAULT_ORG, ChatIdentity.kubeiq_user_id == user_id)
        .order_by(ChatIdentity.created_at)
    )
    return [
        LinkedAccount(
            id=row.id,
            platform="teams" if row.platform == "teams" else "slack",
            name=row.name or row.user_id,
            linked_at=row.created_at,
        )
        for row in found.all()
    ]


async def unlink(session: AsyncSession, user_id: str, identity_id: str | None = None) -> int:
    """Remove the user's chat accounts (one, or all). How many were removed."""
    query = delete(ChatIdentity).where(
        ChatIdentity.org_id == DEFAULT_ORG, ChatIdentity.kubeiq_user_id == user_id
    )
    if identity_id is not None:
        query = query.where(ChatIdentity.id == identity_id)
    done = await session.execute(query.returning(ChatIdentity.id))
    removed = len(done.all())
    await session.commit()
    return removed
