"""Slack: checking that a request is Slack's, and saying things there.

Everything KubeiQ sends is text from a cluster or from a model, so all of it is escaped: Slack
acts on ``<...>``."""

import hashlib
import hmac
import json
import logging
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.chatbot import service
from kubeiq.chatbot.approvals import ApprovalRequest
from kubeiq.chatbot.commands import Part, Result

logger = logging.getLogger(__name__)

API = "https://slack.com/api/"
TIMEOUT = 10
WITHIN = 300  # seconds a signed request stays good: Slack's own rule


def signed(secret: str, raw: bytes, stamp: str | None, signature: str | None, now: float) -> bool:
    """``X-Slack-Signature: v0=<hex HMAC-SHA256 of "v0:<time>:<body>">``."""
    stamp = stamp or ""
    if not stamp.isascii() or not stamp.isdigit() or len(stamp) > 12:
        return False
    if abs(now - int(stamp)) > WITHIN:
        return False
    text = b"v0:" + stamp.encode() + b":" + raw
    expected = b"v0=" + hmac.new(secret.encode(), text, hashlib.sha256).hexdigest().encode()
    return hmac.compare_digest(expected, (signature or "").strip().encode("utf-8", "replace"))


def escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _code(command: str) -> str:
    return "```" + escape(command.replace("```", "'''"))[:2800] + "```"


def part_text(part: Part) -> str:
    lines = [f"*{escape(part.heading)}*", *(escape(line) for line in part.lines)]
    lines += [_code(command) for command in part.commands]
    return "\n".join(lines)[:3900]


def result_text(result: Result, with_parts: bool = True) -> str:
    lines = [f"*{escape(result.summary)}*"]
    if with_parts:
        lines += [part_text(part) for part in result.parts]
    if result.link:
        lines.append(f"<{result.link}|Open in KubeiQ>")
    return "\n\n".join(lines)[:11000]


def is_response_url(url: str) -> bool:
    """Slack's own address for answering a command. Anything else is not posted to."""
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.hostname == "hooks.slack.com" and parts.port is None


async def respond(url: str, text: str, in_channel: bool = True) -> bool:
    if not is_response_url(url):
        return False
    body = {"response_type": "in_channel" if in_channel else "ephemeral", "text": text}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as client:
            response = await client.post(url, json=body)
    except httpx.HTTPError:
        logger.info("Slack did not take the answer to a command")
        return False
    return response.status_code == 200


async def call(token: str, method: str, body: dict[str, Any]) -> dict[str, Any] | None:
    """One Web API call. None when Slack refused it; the reason goes to the log, never the token."""
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as client:
            response = await client.post(
                API + method, json=body, headers={"Authorization": f"Bearer {token}"}
            )
        answer = response.json()
    except (httpx.HTTPError, ValueError):
        logger.info("Slack could not be reached for %s", method)
        return None
    if not isinstance(answer, dict) or not answer.get("ok"):
        error = str(answer.get("error", ""))[:60] if isinstance(answer, dict) else ""
        logger.info("Slack refused %s: %s", method, error)
        return None
    return answer


_kinds: dict[str, tuple[float, str]] = {}  # a cache of Slack's own answer, ten minutes
_KIND_SECONDS = 600.0


def known_kind(user_id: str) -> str | None:
    """What Slack said this user is, when it was asked in the last ten minutes. Asks nobody."""
    kept = _kinds.get(user_id)
    return kept[1] if kept and time.monotonic() - kept[0] < _KIND_SECONDS else None


async def user_kind(token: str, user_id: str) -> str:
    """ "member", "guest" (a guest of the workspace, or someone from another organisation) or
    "unknown" when Slack does not say: no ``users:read`` scope, or it could not be reached."""
    kept = _kinds.get(user_id)
    if kept and time.monotonic() - kept[0] < _KIND_SECONDS:
        return kept[1]
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as client:
            response = await client.post(
                API + "users.info",
                data={"user": user_id},
                headers={"Authorization": f"Bearer {token}"},
            )
        answer = response.json()
    except (httpx.HTTPError, ValueError):
        return "unknown"
    user = answer.get("user") if isinstance(answer, dict) and answer.get("ok") else None
    if not isinstance(user, dict):
        return "unknown"
    outside = ("is_restricted", "is_ultra_restricted", "is_stranger")
    kind = "guest" if any(user.get(flag) for flag in outside) else "member"
    if len(_kinds) > 5000:
        _kinds.clear()
    _kinds[user_id] = (time.monotonic(), kind)
    return kind


async def post(token: str, channel: str, text: str, thread: str | None = None) -> str | None:
    """Post a message. Returns its ``ts``, which is also the id of its thread."""
    body: dict[str, Any] = {"channel": channel, "text": text, "unfurl_links": False}
    if thread:
        body["thread_ts"] = thread
    answer = await call(token, "chat.postMessage", body)
    return str(answer["ts"]) if answer and answer.get("ts") else None


async def post_result(token: str, channel: str, result: Result) -> str | None:
    """The summary as a message, and each diagnosis in its thread."""
    top = await post(token, channel, result_text(result, with_parts=False))
    if top is None:
        return None
    for part in result.parts:
        await post(token, channel, part_text(part), top)
    return top


def approval_blocks(wanted: ApprovalRequest) -> list[dict[str, Any]]:
    text = f"*{escape(wanted.title)}*"
    if wanted.summary:
        text += "\n" + escape(wanted.summary)
    if wanted.command:
        text += "\n" + _code(wanted.command)
    if wanted.link:
        text += f"\n<{wanted.link}|Open in KubeiQ>"
    # The value names the request and nothing else: what it does is read from KubeiQ.
    value = json.dumps({"kind": wanted.kind, "id": wanted.id})
    buttons = [
        {
            "type": "button",
            "action_id": f"kubeiq_{name}",
            "text": {"type": "plain_text", "text": label},
            "value": value,
            **({"style": style} if style else {}),
        }
        for name, label, style in (("approve", "Approve", "primary"), ("reject", "Reject", None))
    ]
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": text[:2900]}},
        {"type": "actions", "block_id": "kubeiq_approval", "elements": buttons},
    ]


async def post_approval(session: AsyncSession, wanted: ApprovalRequest) -> int:
    doc = await service.load(session)
    token = service.secret(doc, "slack", "bot_token")
    if token is None or wanted.expires_at <= datetime.now(UTC):
        return 0
    sent = 0
    for channel in await service.channels_for(session, doc, wanted.cluster_id, wanted.namespace):
        body = {
            "channel": channel,
            "text": escape(wanted.title),
            "blocks": approval_blocks(wanted),
            "unfurl_links": False,
        }
        sent += bool(await call(token, "chat.postMessage", body))
    return sent
