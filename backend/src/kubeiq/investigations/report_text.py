"""An incident report as text: a short Slack message and a Markdown post-mortem.

Names, log lines and event messages come from the cluster, and anyone who can write a log line
can write one that looks like a link, a mention or a heading. Everything from the cluster
passes through ``slack_text``/``markdown_text`` (prose) or a code span or block (refs, evidence,
commands) before it lands in a message.
"""

import re
from collections.abc import Iterable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kubeiq.investigations.report import IncidentReport, IssueReport

SLACK_ISSUES = 5
SLACK_COMMANDS = 3
SLACK_CAUSE = 300
_JOINER = "\u2060"  # invisible; keeps "@" and "#" from starting a mention

# Addresses become clickable on their own, so they are written as code.
_ADDRESS = re.compile(
    r"((?:[A-Za-z][A-Za-z0-9+.-]*://|www\.)[^\s`<>\"']+|[\w.+-]+@[\w-]+\.[\w.-]*\w)"
)
_MENTION = re.compile(r"(?<!\w)([@#])(?=\w)")
_EDGE_UNDERSCORE = re.compile(r"(?<![A-Za-z0-9])_|_(?![A-Za-z0-9])")  # DATABASE_URL stays as it is
_PLACEHOLDER = re.compile(r"<[a-z][a-z0-9-]*>")


def _one_line(text: str) -> str:
    return " ".join(text.split())


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[: limit - 1].rstrip()}…"


# --- Slack -----------------------------------------------------------------------------------

# Slack has no escape character, and people paste this by hand, where "&lt;" would show as typed.
# So the characters it acts on are swapped for ones that look the same.
_SLACK_SWAP = str.maketrans({"<": "‹", ">": "›", "*": "∗", "~": "∼", "`": "'"})  # noqa: RUF001
_SLACK_CONTROL = re.compile(r"<(?=[!@#]|[A-Za-z][A-Za-z0-9+.-]*:|[^>\s]*\|)")


def slack_text(text: str) -> str:
    out = []
    for i, part in enumerate(_ADDRESS.split(_one_line(text))):
        if i % 2:
            out.append(f"`{part}`")
        else:
            part = _EDGE_UNDERSCORE.sub("ˍ", part.translate(_SLACK_SWAP))
            out.append(_MENTION.sub(rf"\1{_JOINER}", part))
    return "".join(out)


def slack_code(text: str) -> str:
    """Commands stay exactly as they are, except what would end the block or call a channel."""
    return f"```\n{_SLACK_CONTROL.sub('< ', text.replace('```', "'''"))}\n```"


def slack(report: "IncidentReport") -> str:
    where = f"{slack_text(report.cluster)}, {slack_text(report.scope)}"
    if not report.issues:
        lines = [f"*No issues found on {where}*", f"Scanned {report.scanned}"]
    elif report.single:
        lines = _slack_issue(report.issues[0], report)
    else:
        lines = [f"*{report.headline} on {where}*", f"Scanned {report.scanned}"]
        for issue in report.issues[:SLACK_ISSUES]:
            lines += ["", *_slack_issue(issue, report)]
        if (more := len(report.issues) - SLACK_ISSUES) > 0:
            lines += ["", f"And {more} more"]
    if report.link:
        lines += ["", report.link]
    return "\n".join(lines)


def _slack_issue(issue: "IssueReport", report: "IncidentReport") -> list[str]:
    where = f"{issue.kind} in {issue.namespace}" if issue.namespace else issue.kind
    if report.single:
        where += f" on {report.cluster}"
    when = f"since {issue.since}" if issue.since else f"found {report.scanned}"
    facts = [slack_text(where), when, *filter(None, [issue.recurrence, issue.resolved])]
    lines = [
        f"*{slack_text(issue.title)}*",
        ", ".join(facts),
        f"*Root cause:* {slack_text(clip(issue.root_cause, SLACK_CAUSE))}",
    ]
    if issue.history:
        lines.append(f"*Before:* {slack_text(clip(issue.history, SLACK_CAUSE))}")
    if issue.note:
        note = slack_text(clip(issue.note, SLACK_CAUSE))
        lines.append(f"*Note from {slack_text(issue.note_by or 'the team')}:* {note}")
    if issue.commands:
        label = "Fix" if issue.fixes else "Look next"
        words = f" {slack_text(issue.caution)}" if issue.caution else ""
        lines.append(f"*{label}:*{words}")
        lines.append(slack_code("\n".join(issue.commands[:SLACK_COMMANDS])))
        if len(issue.commands) > SLACK_COMMANDS:
            lines.append(f"{len(issue.commands) - SLACK_COMMANDS} more commands in the report")
    elif issue.fix_steps:
        lines.append(f"*Fix:* {slack_text(clip(issue.fix_steps[0], SLACK_CAUSE))}")
    return lines


# --- Markdown --------------------------------------------------------------------------------

_MD_SPECIAL = re.compile(r"([\\`*\[\]<>~$|])")
_MD_ENTITY = re.compile(r"&(?=#?\w+;)")
_MD_BLOCK_START = re.compile(r"^(?:([-+=#])|(\d+)([.)]))")


def _longest_run(text: str) -> int:
    return max((len(run) for run in re.findall(r"`+", text)), default=0)


def markdown_text(text: str) -> str:
    out = []
    for i, part in enumerate(_ADDRESS.split(_one_line(text))):
        if i % 2:
            out.append(markdown_code(part))
            continue
        part = _MD_ENTITY.sub(r"\\&", _MD_SPECIAL.sub(r"\\\1", part))
        part = _EDGE_UNDERSCORE.sub(r"\\_", part)
        out.append(_MENTION.sub(rf"\1{_JOINER}", part))
    return _MD_BLOCK_START.sub(
        lambda m: f"\\{m[1]}" if m[1] else f"{m[2]}\\{m[3]}", "".join(out), count=1
    )


def markdown_code(text: str) -> str:
    text = _one_line(text)
    ticks = "`" * (_longest_run(text) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{ticks}{pad}{text}{pad}{ticks}"


def markdown_block(text: str, language: str = "text") -> str:
    fence = "`" * max(3, _longest_run(text) + 1)
    return f"{fence}{language}\n{text}\n{fence}"


def markdown(report: "IncidentReport") -> str:
    parts = [f"# {markdown_text(report.title)}"]
    parts.append(_bullets(f"**{f.label}:** {markdown_text(f.value)}" for f in report.facts))
    if report.link:
        parts[-1] += f"\n- **In KubeiQ:** <{report.link}>"
    parts += ["## Summary", markdown_text(report.summary)]
    parts += [
        "## Timeline",
        _bullets(f"**{t.when}** {t.label}: {markdown_text(t.text)}" for t in report.timeline),
    ]
    if report.timeline_note:
        parts.append(markdown_text(report.timeline_note))
    if report.issues:
        parts.append("## Root Cause" if report.single else "## Root Causes")
    for number, issue in enumerate(report.issues, 1):
        prefix = "" if report.single else f"{number}. "
        parts += [f"### {prefix}{markdown_text(issue.title)}", *_markdown_issue(issue)]
    parts += ["---", f"Made with KubeiQ, {report.made}"]
    return "\n\n".join(parts) + "\n"


def _markdown_issue(issue: "IssueReport") -> list[str]:
    facts = [
        f"**Resource:** {markdown_code(issue.workload)}",
        f"**Severity:** {issue.severity.capitalize()}",
        f"**Confidence:** {issue.confidence}%",
    ]
    if issue.since:
        again = f" ({issue.recurrence})" if issue.recurrence else ""
        facts.append(f"**First seen:** {issue.since}{again}")
    if issue.state:
        facts.append(f"**State:** {issue.state}")
    parts = [_bullets(facts), f"**Root cause:** {markdown_text(issue.root_cause)}"]
    if issue.explanation:
        parts.append(markdown_text(issue.explanation))
    if issue.history:
        parts += ["#### Seen Before", markdown_text(issue.history)]
    if issue.note:
        who = markdown_text(issue.note_by or "the team")
        parts.append(f"Note from {who}: {markdown_text(issue.note)}")
    parts.append("#### Evidence")
    for item in issue.evidence:
        parts += [
            f"{markdown_text(item.title)}, {markdown_code(item.ref)}",
            markdown_block(item.text),
        ]
    if not issue.evidence:
        parts.append("Nothing was recorded that proves this cause. Check it before acting on it.")
    if issue.fix_steps or issue.commands:
        parts.append("#### Fix" if issue.fixes or issue.fix_steps else "#### Look Next")
    if issue.fix_steps:
        parts.append(
            "\n".join(f"{n}. {markdown_text(s)}" for n, s in enumerate(issue.fix_steps, 1))
        )
    if issue.commands:
        parts.append(markdown_block("\n".join(issue.commands), "sh"))
    if any(_PLACEHOLDER.search(c) for c in issue.commands):
        parts.append("Replace the values in angle brackets before running.")
    if issue.verify:
        parts += ["#### Check That It Worked", markdown_block("\n".join(issue.verify), "sh")]
    if issue.prevention:
        parts += ["#### Prevent It Next Time", markdown_text(issue.prevention)]
    if issue.impact:
        parts += ["#### Impact", _bullets(markdown_text(i) for i in issue.impact)]
    if issue.affected:
        parts += ["#### Affected Resources", _bullets(markdown_code(a) for a in issue.affected)]
    return parts


def _bullets(items: Iterable[str]) -> str:
    return "\n".join(f"- {item}" for item in items)
