"""Text other people or a model wrote, on its way into storage or out of KubeiQ."""

import re

from kubeiq.security.redaction import redact

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# Control characters, and the invisible ones that reorder or hide text.
_HIDDEN = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200b\u200e\u200f\u2028-\u202e\u2060-\u206f\ufeff]"
)
_SLACK = 200  # redacted with some text after the cut, so a secret cut in half is still seen
_PLACEHOLDER = re.compile(r"(<[a-z][a-z0-9-]*>)")


def tidy(text: str) -> str:
    """Redacted once more on the way out (a model wrote some of this), with nothing invisible in
    it. Placeholders such as ``DB_PASSWORD=<db-password>`` are not secrets and stay."""
    text = _ANSI.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    parts = _PLACEHOLDER.split(_HIDDEN.sub("", text))
    return "".join(part if i % 2 else redact(part) for i, part in enumerate(parts)).strip()


def clean(value: object, limit: int, lines: bool = False) -> str:
    """Text from outside (an alert, a report in a pod's log), safe to store, show and compare: no
    control or direction-changing characters, no lone surrogates (Postgres refuses both), secrets
    masked, cut to ``limit``. Cut before it is redacted: the patterns are slow on long input."""
    text = str(value)[: limit + _SLACK].encode("utf-8", "replace").decode()
    text = "".join(c if c.isprintable() or (lines and c == "\n") else " " for c in text)
    text = redact(text) if lines else redact(" ".join(text.split()))
    return text.strip()[:limit].rstrip()
