"""Text KubeiQ did not write, made safe to post on a Git host (ADR 0051).

A pull request body and a comment are Markdown that the host acts on: a mention notifies people,
``#12`` and ``Fixes #12`` link and close issues, a line that starts with ``/`` is a command to a
merge bot, and HTML, links and images render. Log lines, events and a model's summary of them can
hold any of that, written by whoever can make a pod print a line.

Three forms, and nothing from a cluster or a model is posted in any other:

- ``code(text)``: one code span. The host shows it letter for letter and acts on none of it.
- ``quoted(text)``: one line of prose for a blockquote (the caller writes the ``> ``), with
  everything a host would act on made plain.
- ``title(text)``: a pull request's title and its commit's message, where there is no Markdown
  to escape with: only letters, digits and a little punctuation are kept.

Every pattern here runs on a line that ``one_line`` already cut to its limit.

Masking secrets is the caller's job (``security.redaction``), before either.
"""

import re
import unicodedata

MAX_LINE = 300
_JOIN = "\u200b"  # zero width space: keeps the text readable and the host from linking it
# "@name" notifies; "#12", "!12", "$12", "&12", "^12", "GH-12" and "~label", "%milestone" link
# (GitHub and GitLab), and "owner/repo#12" does through its "#". "OPS-42" is the key of an issue
# in a tracker (Jira and others) that links, and moves, what names it.
_NAMES = re.compile(r"@")
_NUMBERS = re.compile(r"([#!$&^]|\b[A-Za-z][A-Za-z0-9_]*-)(?=\d)")
_LABELS = re.compile(r"([~%])(?=[\w\"])")
_ADDRESS = re.compile(r"(://|\bwww\.)", re.IGNORECASE)
_EMOJI = re.compile(r":(?=[A-Za-z0-9_+-]{1,40}:)")  # ":shipit:"
_ENTITIES = {"&": "&amp;", "<": "&lt;", ">": "&gt;"}
# Markdown that links ("[", "]", the backslash that would undo these) or only changes how the
# line looks: bold, italics, strike-through, a table, a heading.
_MARKS = re.compile(r"([\\\[\]*_~|#])")
_LIST = re.compile(r"(?:[-+]|\d{1,9}(?=[.)]))")  # "- item", "+ item", "1. item", "1) item"
# What a title keeps. Not "@" and "#" (a mention, an issue to close), not brackets ("[skip ci]").
_NOT_TITLE = re.compile(r"[^A-Za-z0-9 ._/:,+()-]+")
# "GH-12", "OPS-42". Kubernetes names are lower case ("web-2") and are left whole.
_KEY = re.compile(r"\b([A-Z][A-Z0-9_]*|[Gg][Hh])-(?=\d)")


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
    line = _EMOJI.sub(":" + _JOIN, line)
    line = _MARKS.sub(r"\\\1", line)
    line = "".join(_ENTITIES.get(ch, ch) for ch in line)
    if found := _LIST.match(line):  # a list, or a task to tick, inside the quote
        at = 0 if line[0] in "-+" else found.end()
        line = line[:at] + "\\" + line[at:]
    # A merge bot reads a command at the start of a line, whatever stands before it in Markdown.
    return "\\" + line if line.startswith("/") else line


def title(text: object, limit: int = 120) -> str:
    """``text`` as the title of a pull request and the message of its commit. A host acts on
    those too (a mention, ``Fixes #12``, ``[skip ci]``, an issue key, an address) and shows
    them as they are, so nothing can be escaped: what is not a letter, a digit or one of
    ``. _ / : , + ( ) -`` is taken out, ``@`` is written as "at", and an issue key in capitals
    and an address are broken up. The exact values are in the body and in the diff."""
    line = one_line(text, limit).replace("@", " at ")
    line = _NOT_TITLE.sub(" ", line)
    line = _KEY.sub(r"\1 ", line)
    line = _ADDRESS.sub(lambda m: m.group(1)[:-1].rstrip("/") + " ", line)
    return " ".join(line.split())[:limit].rstrip()
