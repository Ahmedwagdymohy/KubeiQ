"""Mask secrets in text before it is stored, shown, or sent to an LLM.

Patterns are intentionally broad: a false positive costs a little context,
a false negative leaks a credential.

Every pattern runs in time linear in the text, whatever the text is: a pod's log, an event or
an alert is written by whoever runs the workload, and a pattern that backtracks on it would hold
the whole server. Three rules keep it so, and ``tests/test_redaction_timing.py`` checks them:

- a pattern starts at one place per run of characters (a lookbehind), not at each character of it;
- what cannot match another way is matched without a way back (``*+``, ``++``, ``(?>...)``);
- a start that fails takes with it the starts that would fail for the same reason.

``tests/test_redaction_equivalence.py`` holds the output to what the patterns gave before.
"""

import json
import math
import re
from collections import Counter
from collections.abc import Callable
from functools import partial
from typing import Any

MASK = "[REDACTED]"

_WORD = r"[A-Za-z0-9_.-]"
# A name is sensitive when it holds one of these words anywhere ("DB_PASSWORD", "githubToken"),
# is or ends in a short form that only counts as a whole word ("DB_PASS", "PGPASS" does not
# exist; "bypass" must not match), or ends in "key" ("AccountKey", "ENCRYPTION_KEY").
#
# The first form is found once and kept (``(?>...)``), and the rest of the name is taken whole
# (``*+``): what follows a name is never one of its own characters (a quote, a space, ``:``, ``=``
# or the end), so no shorter name could match where the whole one does not. Without that, a
# long name made of these words ("tokentokentoken...") was tried from each word in it.
#
# The lookaheads on a first letter (here, in ``_NOT_SECRET`` and in ``_KEY``) change nothing:
# they turn away, at the cost of one character, a place where none of the words can start.
_SENSITIVE_KEY = (
    rf"(?>{_WORD}*(?=[acdpst])(?:"
    r"passw(?:or)?d|passphrase|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|"
    r"client[_-]?secret|credential|auth|signature|cookie|dsn|connection[_-]?string|conn[_-]?str"
    rf")){_WORD}*+"
    rf"|(?:{_WORD}*[^A-Za-z\s\"'])?(?:pass|sas|pat)(?![A-Za-z0-9])"
    rf"|{_WORD}+key(?![A-Za-z0-9])"
)
# Kubernetes field names that hold the name of something, not a secret. A diagnosis needs them
# ("secretName: db-creds" is how a missing Secret is found).
_NOT_SECRET = (
    r"(?!(?=[acist])(?:topologyKey|secretKeyRef|configMapKeyRef|secretRef|secretName|imagePullSecrets?|"  # noqa: S105
    r"tokenExpirationSeconds|automountServiceAccountToken|serviceAccountToken|authorization|"
    r"author|authority)(?![A-Za-z0-9_.-]))"
)
# Where a name is looked for, a separator follows it. Two lookaheads say so before the name is
# read, and change nothing: a name starts with one of its own characters, or with the one
# character that "pass", "sas" or "pat" may follow; and after its run of characters comes the
# separator, or that one character and the short word. Most words of a log stop there.
_KEY = (
    r"""(?:(?=[A-Za-z0-9_.-]|[^A-Za-z\s"'][ps])"""
    rf"""(?={_WORD}*+(?:["']?\s*[:=]|[^A-Za-z\s"'](?:pass|sas|pat)))"""
    rf"""{_NOT_SECRET}(?:{_SENSITIVE_KEY}))"""
)

# Tokens that say what they are by how they start.
_KNOWN_TOKENS = (
    r"(?:AKIA|ASIA)[0-9A-Z]{16}"  # AWS access key id
    r"|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"  # GitHub
    r"|glpat-[A-Za-z0-9_-]{16,}"  # GitLab
    r"|xox[abpors]-[A-Za-z0-9-]{10,}|xapp-[A-Za-z0-9-]{10,}"  # Slack
    r"|sk-[A-Za-z0-9_-]{20,}"  # OpenAI and Anthropic style keys
    r"|(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{8,}|whsec_[A-Za-z0-9]{8,}"  # Stripe
    r"|AIza[0-9A-Za-z_-]{30,}|ya29\.[0-9A-Za-z_-]{20,}"  # Google API key, OAuth token
    r"|(?:kiqpat|kiqalr|kiqshr)_[A-Za-z0-9_-]{20,}"  # our own tokens, alert secrets, links
    r"|SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"  # SendGrid
    r"|npm_[A-Za-z0-9]{30,}|hf_[A-Za-z0-9]{30,}|dop_v1_[a-f0-9]{40,}|shp(?:at|ss)_[a-f0-9]{30,}"
)

_Step = Callable[[str], str]


def _sub(pattern: str, replacement: str | Callable[[re.Match[str]], str]) -> _Step:
    return partial(re.compile(pattern).sub, replacement)


# PEM blocks (private keys, certificates with keys): from a BEGIN line to the first END line
# after it. Once a BEGIN has no END after it, no later one has, so the search stops there.
_PEM_BEGIN = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
_PEM_END = re.compile(r"-----END [A-Z ]*PRIVATE KEY-----")


def _mask_pem(text: str) -> str:
    if "PRIVATE KEY-----" not in text:
        return text
    parts: list[str] = []
    done = 0
    while begin := _PEM_BEGIN.search(text, done):
        end = _PEM_END.search(text, begin.end())
        if end is None:
            break
        parts += (text[done : begin.start()], MASK)
        done = end.end()
    parts.append(text[done:])
    return "".join(parts)


# Credentials embedded in URLs: scheme://user:password@host. The scheme is read once, as the
# whole run of its characters before "://"; it counts when a letter in it starts a word.
_SCHEME_START = re.compile(r"\b[a-zA-Z]")


def _mask_url_password(match: re.Match[str]) -> str:
    start, end = match.span("scheme")
    if _SCHEME_START.search(match.string, start, end) is None:
        return match.group(0)
    return f"{match.group('pre')}{MASK}"


def _mask_jwt(match: re.Match[str]) -> str:
    return match.group(0) if match.group("jwt") is None else MASK


_STEPS: list[_Step] = [
    _mask_pem,
    _sub(
        r"(?P<pre>(?<![a-zA-Z0-9+.-])(?P<scheme>[a-zA-Z0-9+.-]++)://[^\s:/@]++:)[^\s@/]++(?=@)",
        _mask_url_password,
    ),
    # Authorization headers
    _sub(r"(?i)(?P<pre>\b(?:bearer|basic)\s+)[A-Za-z0-9._~+/=-]{8,}", rf"\g<pre>{MASK}"),
    # JSON Web Tokens. A start that is not one takes its run of characters with it: a later
    # "eyJ" in the same run would be followed by the same text and fail the same way.
    _sub(
        r"\beyJ(?:(?P<jwt>[A-Za-z0-9_-]{5,}+\.[A-Za-z0-9_-]{5,}+\.[A-Za-z0-9_-]{5,}+)"
        r"|[A-Za-z0-9_-]*+)",
        _mask_jwt,
    ),
    _sub(rf"(?<![A-Za-z0-9])(?:{_KNOWN_TOKENS})(?![A-Za-z0-9])", MASK),
    # A sensitive name that starts its line: the value runs to the end of the line, spaces
    # included ("DB_PASS=correct horse battery", "password: my secret pass"). The value starts
    # at its first character or, when that is a quote or a bracket, at the space before it.
    # The pattern always ended there, after giving back the spaces one by one and reading the
    # line again each time.
    _sub(
        rf"""(?imx)^(?P<pre>[^\S\n]*+(?:export\s++|-\s++)?{_KEY}\s*+[:=]"""
        r"""(?:\s*+(?!\[REDACTED\]|["'{\[|>])|\s*(?=[^\S\n]\S)))"""
        r"""(?P<v>[^\n]*\S[ \t]+\S[^\n]*)$""",
        rf"\g<pre>{MASK}",
    ),
    # key="quoted value": everything up to the closing quote
    _sub(
        rf"""(?ix)(?P<pre>["']?(?<![A-Za-z0-9_.-]){_KEY}["']?\s*[:=]\s*)"""
        r"""(?P<q>["'])(?!\[REDACTED\])(?:(?!(?P=q)).)+(?P=q)""",
        rf"\g<pre>\g<q>{MASK}\g<q>",
    ),
    # key=value / key: value where the key looks sensitive
    _sub(
        rf"""(?ix)(?P<pre>["']?(?<![A-Za-z0-9_.-]){_KEY}["']?\s*[:=]\s*["']?)"""
        r"""(?!\[REDACTED\])[^\s"',;&}]+""",
        rf"\g<pre>{MASK}",
    ),
]

_SENSITIVE_NAME = re.compile(rf"(?i)^(?:{_SENSITIVE_KEY})$")

# Long random-looking strings with no name to go by. Hex is left alone on purpose: image
# digests, container ids and object UIDs are hex and a diagnosis needs them.
_CANDIDATE = re.compile(r"(?<![A-Za-z0-9+_=-])[A-Za-z0-9+_=-]{32,}(?![A-Za-z0-9+_=-])")
_CANDIDATE_40 = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{40}(?![A-Za-z0-9+/=])")  # AWS secret
_MIN_ENTROPY = 4.4  # bits per character; words and camelCase names stay under 4.2


def _entropy(text: str) -> float:
    counts = Counter(text)
    return -sum(n / len(text) * math.log2(n / len(text)) for n in counts.values())


def _mask_random(match: re.Match[str]) -> str:
    token = match.group(0)
    body = token.rstrip("=")
    mixed = (
        any(c.islower() for c in body)
        and any(c.isupper() for c in body)
        and any(c.isdigit() for c in body)
    )
    return MASK if mixed and _entropy(body) >= _MIN_ENTROPY else token


def redact(text: str) -> str:
    for step in _STEPS:
        text = step(text)
    return _CANDIDATE_40.sub(_mask_random, _CANDIDATE.sub(_mask_random, text))


# sshpass -p x, redis-cli -a x. "redis-cli" is a start only when a "-a" follows in the same
# command; when none does, none does for the next "redis-cli" of that command either.
_SSHPASS_OR_REDIS = re.compile(r"(?i)(?P<pre>\bsshpass\s+-p\s*)[^\s]+|\bredis-cli\b")
_REDIS_PASSWORD = re.compile(r"(?i)(?P<pre>[^|;&\n]*?\s-a\s*)[^\s]+")
_REDIS_COMMAND = re.compile(r"[^|;&\n]*+")


def _mask_option_passwords(text: str) -> str:
    parts: list[str] = []
    done = at = 0
    no_password_before = -1  # where the command of the last "redis-cli" without "-a" ends
    while found := _SSHPASS_OR_REDIS.search(text, at):
        if found.lastgroup != "pre":  # redis-cli
            rest = found.end()
            known = rest <= no_password_before
            password = None if known else _REDIS_PASSWORD.match(text, rest)
            if password is None:
                if not known and (command := _REDIS_COMMAND.match(text, rest)):
                    no_password_before = command.end()
                at = found.start() + 1
                continue
            found = password
        parts += (text[done : found.end("pre")], MASK)
        done = at = found.end()
    parts.append(text[done:])
    return "".join(parts)


# What a command line adds to the patterns above: a secret as the word after its option.
_COMMAND_STEPS: list[_Step] = [
    # --password x, --api-token 'x', -pass x
    _sub(
        rf"""(?ix)(?P<pre>(?<![^\s"'=(])--?(?:{_SENSITIVE_KEY})\s+)(?!-|\[REDACTED\])"""
        r"""(?:"[^"]*"|'[^']*'|[^\s"')]+)""",
        rf"\g<pre>{MASK}",
    ),
    _mask_option_passwords,
    # curl -u name:secret. The name starts after the spaces and "=" that follow the option;
    # "-u=:secret" is the one case where it is the "=" itself.
    _sub(
        r"""(?P<pre>(?:^|\s)(?:-u|--user|--proxy-user)"""
        r"""(?:[\s=]*+["']?[^\s:"']++:|[\s=]*=:))[^\s"']+""",
        rf"\g<pre>{MASK}",
    ),
    # mysql -psecret. A number is a port.
    _sub(r"(?P<pre>\s-p)(?![\d:./]+(?:\s|$)|\[REDACTED\])[^\s=-][^\s]*", rf"\g<pre>{MASK}"),
]


def redact_command(text: str) -> str:
    """``redact`` for text with a command line in it, such as what Falco reports."""
    text = redact(text)
    for step in _COMMAND_STEPS:
        text = step(text)
    return text


def is_sensitive_name(name: str) -> bool:
    """True if an env var / config key name suggests it holds a secret."""
    return bool(_SENSITIVE_NAME.match(name))


def redact_env_value(name: str, value: str) -> str:
    """Mask an environment variable value if its name or content looks secret."""
    return MASK if is_sensitive_name(name) else redact(value)


# Field names that point at a secret by name and hold no value (see _NOT_SECRET).
_NAMES_ONLY = re.compile(rf"(?i)^(?!{_NOT_SECRET})")
_BINARY = {"binaryData", "caBundle"}


def _names_secret(key: str) -> bool:
    return is_sensitive_name(key) and _NAMES_ONLY.match(key) is None


def redact_object(value: Any, key: str = "") -> Any:
    """A Kubernetes object (or any JSON value) with its secrets masked, structure kept.

    Text redaction alone misses what the structure says: ``{name: DB_PASSWORD, value: x}`` in a
    container's environment, ``--password x`` as two arguments, and JSON inside annotations.
    """
    if isinstance(value, dict):
        name = value.get("name")
        clean = {}
        for k, v in value.items():
            if k in _BINARY:
                clean[k] = sorted(v) if isinstance(v, dict) else "[omitted]"
            elif k == "value" and isinstance(name, str) and isinstance(v, str):
                clean[k] = redact_env_value(name, v)
            else:
                clean[k] = redact_object(v, str(k))
        return clean
    if isinstance(value, list):
        items: list[Any] = []
        previous: Any = None
        for item in value:
            flag = previous if isinstance(previous, str) and previous.startswith("-") else ""
            hide = flag and "=" not in flag and _names_secret(flag.lstrip("-"))
            items.append(MASK if hide and isinstance(item, str) else redact_object(item, key))
            previous = item
        return items
    if isinstance(value, str):
        if _names_secret(key):
            return MASK if value else value
        if value.startswith(("{", "[")):
            try:
                return json.dumps(redact_object(json.loads(value)))
            except ValueError:
                pass
        return redact(value)
    return value


def redact_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The last stop before a model: every message text is redacted again, whatever built it."""
    clean: list[dict[str, Any]] = []
    for message in messages:
        content = message.get("content")
        if isinstance(content, str):
            message = {**message, "content": redact(content)}
        elif isinstance(content, list):
            parts = [
                {**part, "text": redact(part["text"])}
                if isinstance(part, dict) and isinstance(part.get("text"), str)
                else part
                for part in content
            ]
            message = {**message, "content": parts}
        clean.append(message)
    return clean
