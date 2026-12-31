"""Text KubeiQ did not write, made safe to post on a Git host (ADR 0051).

A pull request body and a comment are Markdown that the host acts on: a mention notifies people,
``#12`` and ``Fixes #12`` link and close issues, a line that starts with ``/`` is a command to a
merge bot, and HTML, links and images render. Log lines, events and a model's summary of them can
hold any of that, written by whoever can make a pod print a line.

Two forms, and nothing from a cluster or a model is posted in any other:

- ``code(text)``: one code span. The host shows it letter for letter and acts on none of it.
- ``quoted(text)``: one line of prose for a blockquote (the caller writes the ``> ``), with
  everything a host would act on made plain.

Masking secrets is the caller's job (``security.redaction``), before either.
"""

import re
import unicodedata

MAX_LINE = 300
_JOIN = "\u200b"  # zero width space: keeps the text readable and the host from linking it
# "@name" notifies; "#12", "!12", "$12", "&12", "^12", "GH-12" and "~label", "%milestone" link
# (GitHub and GitLab), and "owner/repo#12" does through its "#".
_NAMES = re.compile(r"@")
_NUMBERS = re.compile(r"([#!$&^]|\bGH-)(?=\d)", re.IGNORECASE)
_LABELS = re.compile(r"([~%])(?=[\w\"])")
_ADDRESS = re.compile(r"(://|\bwww\.)", re.IGNORECASE)
_ENTITIES = {"&": "&amp;", "<": "&lt;", ">": "&gt;"}
_MARKS = re.compile(r"([\\\[\]])")


def one_line(text: object, limit: int = MAX_LINE) -> str:
    """``text`` on one line, without characters that are not shown or that change the order
    of what is shown, and no longer than ``limit``."""
    shown = "".join(
        " " if ch.isspace() else ch
        for ch in str(text)
        if ch.isspace() or unicodedata.category(ch) not in ("Cc", "Cf", "Co", "Cs")
    )
    line = " ".join(shown.split())
    return line[: limit - 1] + "…" if len(line) > limit else line


def code(text: object, limit: int = MAX_LINE) -> str:
    """``text`` as one code span. Backticks are the only way out of one, so they are dropped."""
    line = " ".join(one_line(text, limit).replace("`", "").split())
    return f"`{line}`" if line else "`-`"


def quoted(text: object, limit: int = MAX_LINE) -> str:
    """``text`` as one line of prose that mentions nobody, links and closes nothing, runs no
    command and shows no HTML, link or image. Put it after ``> ``."""
    line = one_line(text, limit).replace("`", "'")
    line = _NAMES.sub("@" + _JOIN, line)
    line = _NUMBERS.sub(lambda m: m.group(1) + _JOIN, line)
    line = _LABELS.sub(lambda m: m.group(1) + _JOIN, line)
    line = _ADDRESS.sub(lambda m: m.group(1)[:-1] + _JOIN + m.group(1)[-1], line)
    line = _MARKS.sub(r"\\\1", line)
    line = "".join(_ENTITIES.get(ch, ch) for ch in line)
    # A merge bot reads a command at the start of a line, whatever stands before it in Markdown.
    return "\\" + line if line.startswith("/") else line
