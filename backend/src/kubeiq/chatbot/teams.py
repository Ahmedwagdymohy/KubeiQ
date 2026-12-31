"""Microsoft Teams, through an outgoing webhook: Teams posts what was said to the bot and shows
what KubeiQ answers within a few seconds. Nothing can be said later, so the answer to a scan is
its start and the link; the result is in KubeiQ."""

import base64
import binascii
import hashlib
import hmac
import html
import re

_TAG = re.compile(r"<[^>]{0,2000}>")


def signed(token: str, raw: bytes, header: str | None) -> bool:
    """``Authorization: HMAC <base64 HMAC-SHA256 of the body>``, keyed with the security token
    Teams showed once (itself base64)."""
    scheme, _, given = (header or "").partition(" ")
    if scheme != "HMAC" or not given:
        return False
    try:
        key = base64.b64decode(token.strip(), validate=True)
    except (binascii.Error, ValueError):
        return False
    expected = base64.b64encode(hmac.new(key, raw, hashlib.sha256).digest())
    return hmac.compare_digest(expected, given.strip().encode("utf-8", "replace"))


def said(text: str) -> str:
    """What was typed, without the mention of the bot Teams puts in front of it."""
    plain = html.unescape(_TAG.sub(" ", text[:4000]).replace("&nbsp;", " "))
    words = plain.split()
    # "KubeiQ diagnose -n shop": the bot's own name comes first, however it was named.
    for index, word in enumerate(words[:6]):
        if word.lower() in ("diagnose", "help", "link", "result"):
            return " ".join(words[index:])
    return " ".join(words[1:]) if words else ""


_MARKS = re.compile(r"([\\`*_{}\[\]()#+!|~-])")


def escape(text: str) -> str:
    """Text from the cluster or a model, as Teams must show it: as the characters it is. Teams
    renders Markdown and some HTML, so a log line could otherwise be a link, an image or a
    mention under the bot's name."""
    flat = " ".join(str(text).split())
    return html.escape(_MARKS.sub(r"\\\1", flat), quote=False)


def code(command: str) -> str:
    """A command to copy, in a code span nothing can end early."""
    flat = " ".join(str(command).split()).replace("`", "'")
    return f"`{html.escape(flat, quote=False)}`"


def message(text: str) -> dict[str, str]:
    return {"type": "message", "text": text}


def plain(text: str) -> str:
    """Slack-style marks, as Teams shows them (it takes Markdown)."""
    return text.replace("*", "**").replace("•", "-")
