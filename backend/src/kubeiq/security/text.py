"""Text other people or a model wrote, on its way into storage or out of KubeiQ."""

import re

from kubeiq.security.redaction import redact

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# Control characters, and the invisible ones that reorder or hide text.
_HIDDEN = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200b\u200e\u200f\u2028-\u202e\u2060-\u206f\ufeff]"
)
_PLACEHOLDER = re.compile(r"(<[a-z][a-z0-9-]*>)")


def tidy(text: str) -> str:
    """Redacted once more on the way out (a model wrote some of this), with nothing invisible in
    it. Placeholders such as ``DB_PASSWORD=<db-password>`` are not secrets and stay."""
    text = _ANSI.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    parts = _PLACEHOLDER.split(_HIDDEN.sub("", text))
    return "".join(part if i % 2 else redact(part) for i, part in enumerate(parts)).strip()
