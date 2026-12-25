"""Words from outside in a chat message."""

import re

_UNSAFE = re.compile(r"[<>\[\]*`|~\\@#]")


def plain_name(text: str, most: int = 100) -> str:
    """A name that KubeiQ did not choose, for a chat message: nothing a channel would turn into a
    link, a mention or formatting."""
    text = _UNSAFE.sub("", text).replace("://", " ").replace("www.", "www ")
    text = " ".join(text.split())
    return text if len(text) <= most else f"{text[: most - 1].rstrip()}…"
