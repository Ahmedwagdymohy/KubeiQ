"""Redaction takes time in proportion to the text, whatever the text is.

A pod's log, an event, an annotation or an alert is written by whoever runs the workload, and
redaction runs with the interpreter lock held: a pattern that backtracks on such a text stops
every request. Each text here is the worst one known for one pattern; before the patterns were
rewritten most of them took minutes at this size (64 KB of blank lines took over a minute).

The limit is far above what it takes (about 0.1 to 0.3 s) so that a slow machine does not fail
it, and far below what a quadratic pattern needs (the fastest of the old ones took 6 s).
"""

import random
import time
from collections.abc import Callable

import pytest

from kubeiq.security import text as outside
from kubeiq.security.redaction import (
    MASK,
    is_sensitive_name,
    redact,
    redact_command,
    redact_env_value,
    redact_object,
)
from tests import test_redaction_equivalence as pieces

SIZE = 500_000
LIMIT = 5.0  # seconds


def fill(unit: str, size: int = SIZE) -> str:
    return (unit * (size // len(unit) + 1))[:size]


HOSTILE: dict[str, str] = {
    # -----BEGIN ... PRIVATE KEY----- with no END: each one was searched to the end of the text
    "url: a password of many @": "http://u:" + fill("a@"),
    "url: many passwords with @": fill("://a:b@c@"),
    "url: @ and no end": fill("://a:b@c"),
    "pem: many BEGIN, no END": fill("-----BEGIN PRIVATE KEY-----\n"),
    "pem: BEGIN and a long name": fill("-----BEGIN " + "A" * 200),
    "pem: END without its last dash": "-----BEGIN PRIVATE KEY-----"
    + fill("-----END PRIVATE KEY----"),
    "pem: many whole blocks": fill("-----BEGIN PRIVATE KEY-----\nx\n-----END PRIVATE KEY-----\n"),
    # a key cut short: the lines of the key after a BEGIN line, or before an END line
    "pem: BEGIN and lines of a key": fill(
        "-----BEGIN PRIVATE KEY-----\n" + ("aB3/" * 16 + "\n") * 3
    ),
    "pem: BEGIN and one line without end": "-----BEGIN PRIVATE KEY-----\n" + fill("aB3/"),
    "pem: BEGIN and short words": "-----BEGIN PRIVATE KEY-----" + fill(" ab"),
    "pem: BEGIN and spaces": fill("-----BEGIN PRIVATE KEY-----" + " " * 300 + "x "),
    "pem: BEGIN and written line ends": fill("-----BEGIN PRIVATE KEY-----" + "\\n" * 99 + "x"),
    "pem: END and lines of a key": fill(("aB3/" * 16 + "\n") * 3 + "-----END PRIVATE KEY-----\n"),
    "pem: END again and again": fill("x -----END PRIVATE KEY-----\n"),
    "pem: END after short words": fill("ab ") + "-----END PRIVATE KEY-----",
    "pem: END after one line without end": fill("aB3/") + "\n-----END PRIVATE KEY-----",
    "pem: END after spaces": fill("x" + " " * 300 + "-----END PRIVATE KEY-----"),
    "pem: END after backslashes": fill("a\\" * 50 + "-----END PRIVATE KEY-----"),
    "pem: whole, then END, then BEGIN": fill(
        "-----BEGIN PRIVATE KEY-----\nx\n-----END PRIVATE KEY-----\nab\n-----END PRIVATE KEY-----\n"
    )
    + "-----BEGIN PRIVATE KEY-----\n"
    + "aB3/" * 16,
    # scheme://user:password@: a run of scheme characters was read again from each word in it
    "url: scheme characters, no ://": fill("a."),
    "url: scheme characters, then no user": fill("a.") + "://" + fill("b"),
    "url: scheme characters, then no @": fill("a.") + "://u:" + fill("p"),
    "url: many without @": fill("a://b:c "),
    "url: many with @": fill("a://b:c@d "),
    "url: one long password": "a://b:" + fill("c"),
    "url: plus and minus": fill("aB3+-"),
    "url: after a word, many": fill("_a://b:c@d "),
    "url: after a word, no @": fill("_a://b:c "),
    "url: no scheme, many": fill("://b:c@d"),
    "url: colons and slashes": fill(":/"),
    "authorization: spaces after bearer": fill("bearer" + " " * 50),
    "authorization: one long space": "bearer" + fill(" "),
    # eyJ...: read to the end of the run from each "eyJ" in it
    "jwt: eyJ again and again": fill("eyJ-"),
    "jwt: two parts of three": fill("eyJaaaaaa.aaaaaa-"),
    "jwt: short first part": fill("eyJaaa.aaaaaa."),
    "known token: sk- again and again": fill("sk-"),
    "known token: SendGrid halves": fill("SG.aaaaaaaaaaaaaaaa-"),
    "known token: hex and one more": fill("dop_v1_" + "a" * 60 + "g "),
    # a sensitive name at the start of a line
    "line: blank lines": fill("\n"),
    "line: blank lines with spaces": fill(" \t\n"),
    "line: spaces after the separator": "password:" + fill(" ") + "x",
    "line: spaces after many separators": fill("password:" + " " * 2000 + "x\n"),
    "line: one long value": "password: " + fill("x"),
    "line: one long value with spaces": "password: " + fill("x ") + "\n",
    "line: quote then spaces": "password: '" + fill(" ") + "x",
    "line: name then newlines": fill("password\n"),
    "line: name, separator, newlines": "password:" + fill("\n") + "a b",
    "line: export and nothing": fill("export \n"),
    "line: dashes": fill("- \n"),
    # a name made of sensitive words: tried again from each word in it
    "name: token again and again": fill("token"),
    "name: after a space": " x" + fill("secret") + "!",
    "name: key again and again": " " + fill("key."),
    "name: pass again and again": " " + fill("_pass"),
    "name: one letter": fill("p"),
    "name: many short names": fill("a_key "),
    "name: many names with a separator": fill("aB3="),
    "name: spaces and no separator": fill("token" + " " * 100),
    "name: separator and spaces": fill("token=" + " " * 100),
    "quoted: quotes that do not close": fill("token='a "),
    "quoted: one that does not close": "token='" + fill("a "),
    "random: forty after equals, many": fill("=" + "aB3/" * 10 + " "),
    "random: forty after equals, hex": fill("=" + "0123456789abcdef" * 2 + "01234567 "),
    "random: equals and one long run": "=" + fill("aB3/"),
    "random: equals signs": fill("="),
    "random: one long run": fill("aB3_"),
    "random: runs of forty": fill("aB3/" * 10 + " "),
    "spaces": fill(" "),
    # command lines
    "flag: name of sensitive words": "--" + fill("token"),
    "flag: quote that does not close": fill('--password "a '),
    "redis-cli: again and again, no -a": fill("redis-cli "),
    "redis-cli: -a and nothing after": fill("redis-cli x -a "),
    "redis-cli: one per command": fill("redis-cli x;"),
    "redis-cli: sshpass inside, many": fill("redis-cli sshpass -p x -a y "),
    "redis-cli: many before one -a": fill("redis-cli ") + "-a x",
    "redis-cli: inside the value of -a": fill("redis-cli -a x;"),
    "sshpass: inside its own value": fill("sshpass -p "),
    "sshpass: redis-cli as its value": fill("sshpass -p redis-cli -a x "),
    "sshpass: spaces": fill("sshpass" + " " * 100),
    "user: equals signs": " -u" + fill("="),
    "user: many": fill(" -u=a"),
    "user: a name and no colon": " -u " + fill("a"),
    "mysql: digits": fill(" -p123456789."),
    "mysql: one long number": " -p" + fill("1") + "x",
}


def seconds(work: Callable[[], object]) -> float:
    start = time.perf_counter()
    work()
    return time.perf_counter() - start


@pytest.mark.parametrize("case", list(HOSTILE))
def test_hostile_text(case: str) -> None:
    text = HOSTILE[case]
    assert seconds(lambda: redact_command(text)) < LIMIT


def test_hostile_names_and_objects() -> None:
    name = fill("token") + "!"
    assert seconds(lambda: is_sensitive_name(name)) < LIMIT
    assert seconds(lambda: redact_env_value(name, fill("\n"))) < LIMIT
    nested = {name: fill("eyJ-"), "args": ["--" + fill("secret"), fill("a.")], "x": {name: 1}}
    assert seconds(lambda: redact_object(nested)) < LIMIT


def test_hostile_text_from_outside() -> None:
    """``security/text.py``: what it adds to redaction is linear too."""
    for text in (fill("\x1b[1;"), fill("<a"), fill("<a-"), fill("\x1b["), fill("\r")):
        assert seconds(lambda text=text: outside.tidy(text)) < LIMIT
    for text in (fill("\n"), "password:" + fill(" ") + "x"):
        assert seconds(lambda text=text: outside.clean(text, SIZE, lines=True)) < LIMIT


@pytest.mark.parametrize("seed", range(40))
def test_random_text_repeated(seed: int) -> None:
    """Pieces of every pattern, repeated: a way to find the hostile text nobody thought of."""
    rng = random.Random(seed)  # noqa: S311

    def some(most: int) -> str:
        return "".join(rng.choice(pieces.ALL_PIECES) for _ in range(rng.randint(1, most))) or "a"

    one, other, joint, before, after = some(4), some(4), some(2), some(3), some(3)
    half = SIZE // 4
    for text in (
        before + fill(one, half) + after,
        fill(one, half // 2) + joint + fill(other, half // 2),
        before + fill(one[0], half) + after,
    ):
        assert seconds(lambda text=text: redact_command(text)) < LIMIT


# --- A long line is read to its end -------------------------------------------------------------

SECRET = "hunter2" * 2
LONG_LINE_SECRETS = [
    ("postgres://app:{}@db:5432/orders", SECRET),
    ("DB_PASSWORD={}", SECRET),
    ('"api_key": "{}"', SECRET),
    ("Authorization: Bearer {}", SECRET),
    ("{}", pieces.JWT),
    ("{}", pieces.KNOWN_TOKENS[0]),
    ("{}", pieces.KNOWN_TOKENS[10]),
    ("{}", pieces.RANDOM_32),
    ("-----BEGIN RSA PRIVATE KEY----- {} -----END RSA PRIVATE KEY-----", "MIIEow" + SECRET),
    ("--password {}", SECRET),
    ("sshpass -p {} ssh host", SECRET),
    ("redis-cli -h cache -a {} get k", SECRET),
    ("curl -u admin:{} https://x/", SECRET),
    ("mysql -uroot -p{} shop", SECRET),
]
# Around the sizes other code cuts text to (8,192 characters, 64 KB), and at both ends.
OFFSETS = [0, 1, 4_095, 8_191, 8_192, 8_193, 65_535, 65_536, 65_537, 250_000, 499_000]


@pytest.mark.parametrize("turn", range(len(OFFSETS)))
@pytest.mark.parametrize("filler", ["word ", "x=1 "])
def test_secrets_anywhere_in_a_long_line(filler: str, turn: int) -> None:
    """No line is too long to be read: nothing is skipped and nothing is read in pieces, so
    there is no edge for a secret to straddle. One line of 500 KB holds every kind of secret,
    each at (or, when two meet, right after) one of the offsets; over the turns each kind
    stands at each offset, and is masked there."""
    placed = sorted(
        (OFFSETS[(turn + index) % len(OFFSETS)], line.format(secret), secret)
        for index, (line, secret) in enumerate(LONG_LINE_SECRETS)
    )
    text = "log"  # not a name: one that starts its line would take the whole line as its value
    for offset, shown, _ in placed:
        text += f"{fill(filler, max(offset - len(text), 0))} {shown} ;"
    text += fill(filler, max(SIZE - len(text), 0))
    assert "\n" not in text and len(text) >= SIZE
    masked = redact_command(text)
    assert masked.count(MASK) >= len(placed)
    for _, shown, secret in placed:
        assert secret not in masked, (shown, turn)


def test_a_long_line_is_one_line() -> None:
    """The value of a name that starts its line runs to the end of the line, however far."""
    value = fill("correct horse battery staple ")
    assert redact(f"DB_PASS={value}") == f"DB_PASS={MASK}"
    assert redact(f"first\n  password: {value}\nlast") == f"first\n  password: {MASK}\nlast"
    quoted = fill("a b ")
    assert redact(f"x token='{quoted}' y") == f"x token='{MASK}' y"
    body = fill("MIIEow0BAQEFAASCBKcw\n")
    block = f"-----BEGIN PRIVATE KEY-----\n{body}-----END PRIVATE KEY-----"
    assert redact(f"a {block} b {block} c") == f"a {MASK} b {MASK} c"
