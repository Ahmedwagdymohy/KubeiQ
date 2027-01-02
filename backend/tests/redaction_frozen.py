"""The redaction module as it was before it was made linear, kept word for word
but for the list of KubeiQ's own token prefixes, which follows the module's.

The tests compare the module in use with this copy (see ``test_redaction_equivalence``). It is
quadratic on long input: only ever call it with short text.
"""

import json
import math
import re
from collections import Counter
from typing import Any

MASK = "[REDACTED]"

_WORD = r"[A-Za-z0-9_.-]"
# A name is sensitive when it holds one of these words anywhere ("DB_PASSWORD", "githubToken"),
# is or ends in a short form that only counts as a whole word ("DB_PASS", "PGPASS" does not
# exist; "bypass" must not match), or ends in "key" ("AccountKey", "ENCRYPTION_KEY").
_SENSITIVE_KEY = (
    rf"{_WORD}*(?:"
    r"passw(?:or)?d|passphrase|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|"
    r"client[_-]?secret|credential|auth|signature|cookie|dsn|connection[_-]?string|conn[_-]?str"
    rf"){_WORD}*"
    rf"|(?:{_WORD}*[^A-Za-z\s\"'])?(?:pass|sas|pat)(?![A-Za-z0-9])"
    rf"|{_WORD}+key(?![A-Za-z0-9])"
)
# Kubernetes field names that hold the name of something, not a secret. A diagnosis needs them
# ("secretName: db-creds" is how a missing Secret is found).
_NOT_SECRET = (
    r"(?!(?:topologyKey|secretKeyRef|configMapKeyRef|secretRef|secretName|imagePullSecrets?|"  # noqa: S105
    r"tokenExpirationSeconds|automountServiceAccountToken|serviceAccountToken|authorization|"
    r"author|authority)(?![A-Za-z0-9_.-]))"
)
_KEY = rf"(?:{_NOT_SECRET}(?:{_SENSITIVE_KEY}))"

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

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # PEM blocks (private keys, certificates with keys)
    (
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
        MASK,
    ),
    # Credentials embedded in URLs: scheme://user:password@host
    (
        re.compile(r"(?P<pre>\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s:/@]+:)[^\s@/]+(?=@)"),
        rf"\g<pre>{MASK}",
    ),
    # Authorization headers
    (re.compile(r"(?i)(?P<pre>\b(?:bearer|basic)\s+)[A-Za-z0-9._~+/=-]{8,}"), rf"\g<pre>{MASK}"),
    # JSON Web Tokens
    (re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"), MASK),
    (re.compile(rf"(?<![A-Za-z0-9])(?:{_KNOWN_TOKENS})(?![A-Za-z0-9])"), MASK),
    # A sensitive name that starts its line: the value runs to the end of the line, spaces
    # included ("DB_PASS=correct horse battery", "password: my secret pass").
    (
        re.compile(
            rf"""(?imx)^(?P<pre>\s*(?:export\s+|-\s+)?{_KEY}\s*[:=]\s*)(?!\[REDACTED\]|["'{{\[|>])"""
            r"""(?P<v>[^\n]*\S[ \t]+\S[^\n]*)$"""
        ),
        rf"\g<pre>{MASK}",
    ),
    # key="quoted value": everything up to the closing quote
    (
        re.compile(
            rf"""(?ix)(?P<pre>["']?(?<![A-Za-z0-9_.-]){_KEY}["']?\s*[:=]\s*)"""
            r"""(?P<q>["'])(?!\[REDACTED\])(?:(?!(?P=q)).)+(?P=q)"""
        ),
        rf"\g<pre>\g<q>{MASK}\g<q>",
    ),
    # key=value / key: value where the key looks sensitive
    (
        re.compile(
            rf"""(?ix)(?P<pre>["']?(?<![A-Za-z0-9_.-]){_KEY}["']?\s*[:=]\s*["']?)"""
            r"""(?!\[REDACTED\])[^\s"',;&}]+"""
        ),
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
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return _CANDIDATE_40.sub(_mask_random, _CANDIDATE.sub(_mask_random, text))


# What a command line adds to the patterns above: a secret as the word after its option.
_COMMAND_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # --password x, --api-token 'x', -pass x, sshpass -p x, redis-cli -a x
    (
        re.compile(
            rf"""(?ix)(?P<pre>(?<![^\s"'=(])--?(?:{_SENSITIVE_KEY})\s+)(?!-|\[REDACTED\])"""
            r"""(?:"[^"]*"|'[^']*'|[^\s"')]+)"""
        ),
        rf"\g<pre>{MASK}",
    ),
    (
        re.compile(r"(?i)(?P<pre>\bsshpass\s+-p\s*|\bredis-cli\b[^|;&\n]*?\s-a\s*)[^\s]+"),
        rf"\g<pre>{MASK}",
    ),
    # curl -u name:secret
    (
        re.compile(r"""(?P<pre>(?:^|\s)(?:-u|--user|--proxy-user)[\s=]*["']?[^\s:"']+:)[^\s"']+"""),
        rf"\g<pre>{MASK}",
    ),
    # mysql -psecret. A number is a port.
    (re.compile(r"(?P<pre>\s-p)(?![\d:./]+(?:\s|$)|\[REDACTED\])[^\s=-][^\s]*"), rf"\g<pre>{MASK}"),
]


def redact_command(text: str) -> str:
    """``redact`` for text with a command line in it, such as what Falco reports."""
    text = redact(text)
    for pattern, replacement in _COMMAND_PATTERNS:
        text = pattern.sub(replacement, text)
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
