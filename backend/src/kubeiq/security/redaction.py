"""Mask secrets in text before it is stored, shown, or sent to an LLM.

Patterns are intentionally broad: a false positive costs a little context,
a false negative leaks a credential.

Every pattern runs in time linear in the text, whatever the text is: a pod's log, an event or
an alert is written by whoever runs the workload, and a pattern that backtracks on it would hold
the whole server. Three rules keep it so, and ``tests/test_redaction_timing.py`` checks them:

- a pattern starts at one place per run of characters (a lookbehind), not at each character of it;
- what cannot match another way is matched without a way back (``*+``, ``++``, ``(?>...)``);
- a start that fails takes with it the starts that would fail for the same reason.

The patterns come in two groups. ``_STEPS`` (and ``_COMMAND_STEPS`` for command lines) mask one
after the other. ``_MORE`` (and ``_COMMAND_MORE``) is what they miss: a private key cut short, a
URL password right after a word or with an "@" in it, a secret right after "=", ``sshpass`` and
``redis-cli`` inside one another. It is looked for in the text as it came and masked on top, so it
can only add to what is masked. ``tests/test_redaction_equivalence.py`` holds the first group to
the output it gave before it was made linear, and the whole to that output with nothing hidden
shown again; ``tests/test_redaction_gaps.py`` says what the second group masks, and what it must
leave.
"""

import json
import math
import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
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
    r"|kiq(?:pat|alr|shr|oat|ort|oac)_[A-Za-z0-9_-]{20,}"  # our own tokens, secrets and links
    r"|SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"  # SendGrid
    r"|npm_[A-Za-z0-9]{30,}|hf_[A-Za-z0-9]{30,}|dop_v1_[a-f0-9]{40,}|shp(?:at|ss)_[a-f0-9]{30,}"
)

# A pattern says where the secrets are: the spans of the text to mask, in order, none over
# another. Nothing else is ever done to the text, so what one pattern masks no later one shows.
_Span = tuple[int, int]
_Finder = Callable[[str], Iterable[_Span]]


def _masked(text: str, spans: Iterable[_Span]) -> str:
    parts: list[str] = []
    done = 0
    for start, end in spans:
        parts += (text[done:start], MASK)
        done = end
    if not parts:
        return text
    parts.append(text[done:])
    return "".join(parts)


def _after_pre(match: re.Match[str]) -> _Span:
    return match.end("pre"), match.end()


def _find(pattern: str, where: Callable[[re.Match[str]], _Span | None] = _after_pre) -> _Finder:
    """The spans of a pattern: by default what follows its group ``pre``."""
    compiled = re.compile(pattern)

    def spans(text: str) -> Iterator[_Span]:
        for match in compiled.finditer(text):
            if (span := where(match)) is not None:
                yield span

    return spans


# PEM blocks (private keys, certificates with keys): from a BEGIN line to the first END line
# after it. Once a BEGIN has no END after it, no later one has, so the search stops there.
_PEM_BEGIN = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
_PEM_END = re.compile(r"-----END [A-Z ]*PRIVATE KEY-----")


def _private_keys(text: str) -> Iterator[_Span]:
    if "PRIVATE KEY-----" not in text:
        return
    done = 0
    while begin := _PEM_BEGIN.search(text, done):
        end = _PEM_END.search(text, begin.end())
        if end is None:
            break
        yield begin.start(), end.end()
        done = end.end()


# Credentials embedded in URLs: scheme://user:password@host. The scheme is read once, as the
# whole run of its characters before "://"; it counts when a letter in it starts a word.
_SCHEME_START = re.compile(r"\b[a-zA-Z]")


def _url_password(match: re.Match[str]) -> _Span | None:
    start, end = match.span("scheme")
    if _SCHEME_START.search(match.string, start, end) is None:
        return None
    return _after_pre(match)


def _jwt(match: re.Match[str]) -> _Span | None:
    return None if match.group("jwt") is None else match.span()


def _between_quotes(match: re.Match[str]) -> _Span:
    return match.end("q"), match.end() - 1


# Long random-looking strings with no name to go by. Hex is left alone on purpose: image
# digests, container ids and object UIDs are hex and a diagnosis needs them.
_MIN_ENTROPY = 4.4  # bits per character; words and camelCase names stay under 4.2


def _entropy(text: str) -> float:
    counts = Counter(text)
    return -sum(n / len(text) * math.log2(n / len(text)) for n in counts.values())


def _random(match: re.Match[str]) -> _Span | None:
    body = match.group(0).rstrip("=")
    mixed = (
        any(c.islower() for c in body)
        and any(c.isupper() for c in body)
        and any(c.isdigit() for c in body)
    )
    return match.span() if mixed and _entropy(body) >= _MIN_ENTROPY else None


_STEPS: list[_Finder] = [
    _private_keys,
    _find(
        r"(?P<pre>(?<![a-zA-Z0-9+.-])(?P<scheme>[a-zA-Z0-9+.-]++)://[^\s:/@]++:)[^\s@/]++(?=@)",
        _url_password,
    ),
    # Authorization headers
    _find(r"(?i)(?P<pre>\b(?:bearer|basic)\s+)[A-Za-z0-9._~+/=-]{8,}"),
    # JSON Web Tokens. A start that is not one takes its run of characters with it: a later
    # "eyJ" in the same run would be followed by the same text and fail the same way.
    _find(
        r"\beyJ(?:(?P<jwt>[A-Za-z0-9_-]{5,}+\.[A-Za-z0-9_-]{5,}+\.[A-Za-z0-9_-]{5,}+)"
        r"|[A-Za-z0-9_-]*+)",
        _jwt,
    ),
    _find(rf"(?<![A-Za-z0-9])(?:{_KNOWN_TOKENS})(?![A-Za-z0-9])", re.Match.span),
    # A sensitive name that starts its line: the value runs to the end of the line, spaces
    # included ("DB_PASS=correct horse battery", "password: my secret pass"). The value starts
    # at its first character or, when that is a quote or a bracket, at the space before it.
    # The pattern always ended there, after giving back the spaces one by one and reading the
    # line again each time.
    _find(
        rf"""(?imx)^(?P<pre>[^\S\n]*+(?:export\s++|-\s++)?{_KEY}\s*+[:=]"""
        r"""(?:\s*+(?!\[REDACTED\]|["'{\[|>])|\s*(?=[^\S\n]\S)))"""
        r"""(?P<v>[^\n]*\S[ \t]+\S[^\n]*)$"""
    ),
    # key="quoted value": everything up to the closing quote
    _find(
        rf"""(?ix)(?P<pre>["']?(?<![A-Za-z0-9_.-]){_KEY}["']?\s*[:=]\s*)"""
        r"""(?P<q>["'])(?!\[REDACTED\])(?:(?!(?P=q)).)+(?P=q)""",
        _between_quotes,
    ),
    # key=value / key: value where the key looks sensitive
    _find(
        rf"""(?ix)(?P<pre>["']?(?<![A-Za-z0-9_.-]){_KEY}["']?\s*[:=]\s*["']?)"""
        r"""(?!\[REDACTED\])[^\s"',;&}]+"""
    ),
    # Random-looking strings of 32 characters and more, then of exactly 40 with "/" (AWS secret)
    _find(r"(?<![A-Za-z0-9+_=-])[A-Za-z0-9+_=-]{32,}(?![A-Za-z0-9+_=-])", _random),
    _find(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{40}(?![A-Za-z0-9+/=])", _random),
]

# --- What the patterns above miss ---------------------------------------------------------------
#
# Found in the text as it came and masked on top of what the patterns mask, so that the result
# shows nothing that they hide (see ``_redact``).

# A private key cut short. Callers cut text (to about 8,000 characters, a pod's log to 64 KB),
# so the END line is often gone, or the BEGIN line when the text starts inside the key. What is
# masked is the key as far as it goes: lines of base64 and the two header lines of an encrypted
# key, apart by line ends, spaces (a key folded onto one line) or a written "\n" (a key inside
# a JSON string). A line counts when it is 20 characters or more, and so does one shorter piece
# next to such lines or at the cut: the first other word ends the key. A BEGIN or END line with
# no such line next to it is a mention of one and stays.
_KEY_GAP = r"(?:\s|\\+[nrt])*+"
_KEY_LINE = (
    r"(?=[A-Za-z0-9+/]{20}|[A-Za-z0-9+/]{0,19}+\[REDACTED\])"
    r"(?:[A-Za-z0-9+/]++|\[REDACTED\])++={0,2}+"
)
_KEY_HEADER = r"(?:Proc-Type|DEK-Info):[ \t]*+[A-Za-z0-9,-]++"
_KEY_PIECE = r"[A-Za-z0-9+/]++={0,2}+"
_KEY_AFTER_BEGIN = re.compile(
    rf"(?:{_KEY_GAP}(?:{_KEY_HEADER}|{_KEY_LINE}))++(?:{_KEY_GAP}{_KEY_PIECE})?+"
    rf"|{_KEY_GAP}{_KEY_PIECE}(?={_KEY_GAP}\Z)"
)
# The same read from the END line back to the start of the text, on the text reversed. There
# the letter of a written "\n" comes first: a character with a backslash after it is not the
# key's.
_BACK_GAP = r"(?:\s|[nrt]\\+)*+"
_BACK_CHAR = r"[A-Za-z0-9+/](?!\\)"
_BACK_LINE = (
    rf"={{0,2}}+(?=(?:{_BACK_CHAR}){{20}}|(?:{_BACK_CHAR}){{0,19}}+\]DETCADER\[)"
    rf"(?:(?:{_BACK_CHAR})++|\]DETCADER\[)++"
)
_BACK_LAST = rf"={{0,2}}+(?:{_BACK_CHAR}){{1,19}}+(?!{_BACK_CHAR}|\])"  # a key's short last line
_BACK_PIECE = rf"={{0,2}}+(?:{_BACK_CHAR})++"
_KEY_BEFORE_END = re.compile(
    rf"(?:{_BACK_GAP}{_BACK_LAST})?+(?:{_BACK_GAP}{_BACK_LINE})++"
    rf"(?:{_BACK_GAP}{_BACK_PIECE}(?={_BACK_GAP}\Z))?+"
    rf"|(?:{_BACK_GAP}{_BACK_LAST})?{_BACK_GAP}{_BACK_PIECE}(?={_BACK_GAP}\Z)"
)


def _cut_private_keys(text: str) -> Iterator[_Span]:
    if "PRIVATE KEY-----" not in text:
        return
    backwards = ""
    done = 0
    while True:
        begin = _PEM_BEGIN.search(text, done)
        end = _PEM_END.search(text, begin.end()) if begin else None
        # END lines that no BEGIN line opens: the text starts inside the key
        for last in _PEM_END.finditer(text, done, begin.start() if begin else len(text)):
            backwards = backwards or text[::-1]
            if key := _KEY_BEFORE_END.match(backwards, len(text) - last.start()):
                yield len(text) - key.end(), last.end()
        if end is None:
            break
        done = end.end()
    while begin:  # BEGIN lines that no END line closes: the text ends inside the key
        key = _KEY_AFTER_BEGIN.match(text, begin.end())
        if key:
            yield begin.start(), key.end()
        begin = _PEM_BEGIN.search(text, key.end() if key else begin.end())


# scheme://user:password@host where no letter of the scheme starts a word, which the pattern
# above asks for: "url=_http://app:pw@db", a scheme right after a letter that is not ASCII, or
# no scheme at all. Whatever stands before "://", "user:password@" after it is a credential.
_URL_PASSWORD = re.compile(
    r"(?<![a-zA-Z0-9+.-])(?P<scheme>[a-zA-Z0-9+.-]*+)://[^\s:/@]++:(?P<password>[^\s@/]++)(?=@)"
)


def _url_passwords_after_a_word(text: str) -> Iterator[_Span]:
    for match in _URL_PASSWORD.finditer(text):
        if _SCHEME_START.search(text, *match.span("scheme")) is None:
            yield match.span("password")


# A password with an "@" in it that nobody encoded: "http://app:p@ss@db". The patterns above end
# the password at its first "@"; it goes on to the last one before the address ends.
_URL_PASSWORD_WITH_AT = re.compile(
    r"""://[^\s:/@]++:(?P<password>[^\s@/"'<>]++@[^\s/"'<>]*)(?=@)"""
)


def _url_passwords_with_at(text: str) -> Iterator[_Span]:
    for match in _URL_PASSWORD_WITH_AT.finditer(text):
        yield match.span("password")


# The 40 random-looking characters of the last pattern above, right after "=". That pattern
# turns "=" away, as it would be the padding of something longer, but padding ends a string and
# never starts one: here "=" is what stands between a name and its value ("AWS_SK=wJalr...",
# "detail=..."). The same test of what looks random applies, so a path, a digest in hex or the
# name of a resource is masked no more often after "=" than after a space.
_RANDOM_AFTER_EQUALS = re.compile(r"(?<==)[A-Za-z0-9+/]{40}(?![A-Za-z0-9+/=])")


def _random_after_equals(text: str) -> Iterator[_Span]:
    for match in _RANDOM_AFTER_EQUALS.finditer(text):
        if span := _random(match):
            yield span


_MORE: list[_Finder] = [
    _cut_private_keys,
    _url_passwords_after_a_word,
    _url_passwords_with_at,
    _random_after_equals,
]

_SENSITIVE_NAME = re.compile(rf"(?i)^(?:{_SENSITIVE_KEY})$")


def _merged(spans: Iterable[_Span]) -> list[_Span]:
    """In order, with spans that touch or overlap made one."""
    merged: list[_Span] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        elif end > start:
            merged.append((start, end))
    return merged


def _moved(marks: list[_Span], spans: list[_Span]) -> list[_Span]:
    """Where ``marks`` stand once ``spans`` of the same text are masked. A mark that starts or
    ends inside a span takes the whole mask that replaces the span."""
    if not spans:
        return marks
    moved: list[_Span] = []
    at, shift = 0, 0  # spans[:at] end before the mark; shift is how much they grew the text
    for start, end in marks:
        while at < len(spans) and spans[at][1] <= start:
            shift += len(MASK) - (spans[at][1] - spans[at][0])
            at += 1
        inside = at < len(spans) and spans[at][0] <= start
        new_start = (spans[at][0] if inside else start) + shift
        while at < len(spans) and spans[at][1] <= end:
            shift += len(MASK) - (spans[at][1] - spans[at][0])
            at += 1
        inside = at < len(spans) and spans[at][0] < end
        moved.append((new_start, spans[at][0] + shift + len(MASK) if inside else end + shift))
    return _merged(moved)


def _with_masks_beside(text: str, marks: list[_Span]) -> Iterator[_Span]:
    """Each mark with the masks that touch it: one mask is written for all of it."""
    for start, end in marks:
        while text.startswith(MASK, end):
            end += len(MASK)
        while start >= len(MASK) and text.startswith(MASK, start - len(MASK)):
            start -= len(MASK)
        yield start, end


def _redact(text: str, steps: list[_Finder], more: list[_Finder]) -> str:
    """``steps`` one after the other, each on what the one before left. ``more`` is looked for
    in the text as it came and masked last, wherever those places have moved to: the result is
    what the steps give with more of it masked, never with less."""
    marks = _merged(span for find in more for span in find(text))
    for step in steps:
        if marks:
            spans = list(step(text))
            marks = _moved(marks, spans)
            text = _masked(text, spans)
        else:
            text = _masked(text, step(text))
    return _masked(text, _merged(_with_masks_beside(text, marks))) if marks else text


def redact(text: str) -> str:
    return _redact(text, _STEPS, _MORE)


# sshpass -p x, redis-cli -a x. "redis-cli" is a start only when a "-a" follows in the same
# command; when none does, none does for the next "redis-cli" of that command either.
_SSHPASS_OR_REDIS = re.compile(r"(?i)(?P<pre>\bsshpass\s+-p\s*)[^\s]+|\bredis-cli\b")
_REDIS_PASSWORD = re.compile(r"(?i)(?P<pre>[^|;&\n]*?\s-a\s*)[^\s]+")
_REDIS_COMMAND = re.compile(r"[^|;&\n]*+")


def _option_passwords(text: str) -> Iterator[_Span]:
    at = 0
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
        yield _after_pre(found)
        at = found.end()


# What a command line adds to the patterns above: a secret as the word after its option.
_COMMAND_STEPS: list[_Finder] = [
    # --password x, --api-token 'x', -pass x
    _find(
        rf"""(?ix)(?P<pre>(?<![^\s"'=(])--?(?:{_SENSITIVE_KEY})\s+)(?!-|\[REDACTED\])"""
        r"""(?:"[^"]*"|'[^']*'|[^\s"')]+)"""
    ),
    _option_passwords,
    # curl -u name:secret. The name starts after the spaces and "=" that follow the option;
    # "-u=:secret" is the one case where it is the "=" itself.
    _find(
        r"""(?P<pre>(?:^|\s)(?:-u|--user|--proxy-user)"""
        r"""(?:[\s=]*+["']?[^\s:"']++:|[\s=]*=:))[^\s"']+"""
    ),
    # mysql -psecret. A number is a port.
    _find(r"(?P<pre>\s-p)(?![\d:./]+(?:\s|$)|\[REDACTED\])[^\s=-][^\s]*"),
]
# "sshpass -p x" and "redis-cli ... -a x" one inside the other. The pattern above reads the
# text once, left to right: a "redis-cli" that takes an "sshpass" on its way to "-a" leaves
# that password in place, and the value of "sshpass -p" can hold the "redis-cli" whose "-a"
# then goes unseen. Here each is looked for on its own, and inside the value of the one before.
_SSHPASS = re.compile(r"(?i)(?P<pre>\bsshpass\s+-p\s*)[^\s]+")
_REDIS = re.compile(r"(?i)\bredis-cli\b")


def _option_passwords_inside_another(text: str) -> Iterator[_Span]:
    at = 0
    while found := _SSHPASS.search(text, at):
        yield _after_pre(found)
        at = found.end("pre")
    at = 0
    no_password_before = -1  # as in ``_option_passwords``
    while found := _REDIS.search(text, at):
        rest = found.end()
        known = rest <= no_password_before
        password = None if known else _REDIS_PASSWORD.match(text, rest)
        at = found.start() + 1
        if password:
            yield _after_pre(password)
            at = max(at, password.end("pre"))  # a "redis-cli" before this "-a" has the same one
        elif not known and (command := _REDIS_COMMAND.match(text, rest)):
            no_password_before = command.end()


_COMMAND_MORE: list[_Finder] = [_option_passwords_inside_another]


def redact_command(text: str) -> str:
    """``redact`` for text with a command line in it, such as what Falco reports."""
    return _redact(text, _STEPS + _COMMAND_STEPS, _MORE + _COMMAND_MORE)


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
