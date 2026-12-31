"""The redaction patterns mask what they masked before, and since then only more.

``tests/redaction_frozen.py`` is the module as it was before it was made linear. Every text
below goes through both, and two things must hold:

- pattern for pattern, and all patterns together, the output is the same string as before;
- what was added since (``_MORE`` in the module: keys cut short, a secret right after "=", a URL
  glued to the word before it, an option inside another command) only masks more. Where none of
  it finds anything the final output is still the same string; where it does, the final output
  is the old one with more of it masked (``masks_at_least``), never with less.

The texts: every case of the other redaction tests, each kind of secret the module knows in a
realistic line (at the start, in the middle and at the end of it), private keys whole and cut
short, URLs with credentials in many forms, near misses, and random mixes of the pieces the
patterns are made of. The mixes are short on purpose: the old patterns are quadratic.
"""

import json
import random
import re
import string
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from kubeiq.security import redaction as new
from tests import redaction_frozen as old
from tests import test_redaction as plain

MASK = new.MASK


def _old_step(
    pattern: re.Pattern[str], replacement: str | Callable[..., str]
) -> Callable[[str], str]:
    return lambda text: pattern.sub(replacement, text)


def _new_step(find: Callable[[str], Any]) -> Callable[[str], str]:
    return lambda text: new._masked(text, find(text))


def _new_steps(steps: list[Any]) -> Callable[[str], str]:
    return lambda text: new._redact(text, steps, [])


# One pattern at a time as well as all together: a later pattern can hide what an earlier one
# got wrong ("password=..." masks a URL the URL pattern missed).
TEXT_STEPS = ["pem", "url", "authorization", "jwt", "known-token", "line", "quoted", "pair"]
RANDOM_STEPS = ["random-32", "random-40"]
COMMAND_STEPS = ["flag", "sshpass-redis", "user", "mysql"]
OLD_STEPS = [
    *(_old_step(*before) for before in old._PATTERNS),
    _old_step(old._CANDIDATE, old._mask_random),
    _old_step(old._CANDIDATE_40, old._mask_random),
    *(_old_step(*before) for before in old._COMMAND_PATTERNS),
]
NEW_STEPS = [*new._STEPS, *new._COMMAND_STEPS]
STEPS: dict[str, tuple[Callable[[str], str], Callable[[str], str]]] = {
    **{
        name: (before, _new_step(after))
        for name, before, after in zip(
            [*TEXT_STEPS, *RANDOM_STEPS, *COMMAND_STEPS], OLD_STEPS, NEW_STEPS, strict=True
        )
    },
    "redact": (old.redact, _new_steps(new._STEPS)),
    "redact_command": (old.redact_command, _new_steps(NEW_STEPS)),
}
# The functions callers use, with what was added since the patterns were frozen.
FINAL: list[tuple[Callable[[str], str], Callable[[str], str], list[Any]]] = [
    (old.redact, new.redact, new._MORE),
    (old.redact_command, new.redact_command, [*new._MORE, *new._COMMAND_MORE]),
]


def masks_at_least(before: str, after: str) -> bool:
    """True when ``after`` is ``before`` with more of it masked: it shows nothing that
    ``before`` hides. Each piece ``after`` shows must stand in ``before``, in the same order,
    the first at its start and the last at its end; the earliest place for each is enough."""
    shown = after.split(MASK)
    if len(shown) == 1:
        return after == before
    if not before.startswith(shown[0]) or not before.endswith(shown[-1]):
        return False
    at = len(shown[0])
    for piece in shown[1:-1]:
        found = before.find(piece, at)
        if found < 0:
            return False
        at = found + len(piece)
    return at <= len(before) - len(shown[-1])


def test_the_rule_for_masking_more() -> None:
    assert masks_at_least(f"a {MASK} c", f"a {MASK}")
    assert masks_at_least("a b c", f"a {MASK} c")
    assert masks_at_least(f"a {MASK} b {MASK} c", f"a {MASK} c")
    assert masks_at_least(f"a={MASK} b=x", f"a={MASK} b={MASK}")
    assert masks_at_least("abc", MASK)
    assert not masks_at_least(f"a {MASK} c", "a b c")
    assert not masks_at_least(f"key={MASK} user=x", f"key=hunter2 user={MASK}")
    assert not masks_at_least(f"a {MASK} c", f"a {MASK} b c")
    assert not masks_at_least(f"{MASK} tail", f"x {MASK}")
    assert not masks_at_least("a b", "a c")


def added(text: str) -> set[str]:
    """Which of the additions find something in the text: the reason its output may differ."""
    return {find.__name__.strip("_") for find in FINAL[1][2] if any(True for _ in find(text))}


def same(text: str, steps: list[str] | None = None) -> None:
    for name in steps or list(STEPS):
        before, after = STEPS[name]
        expected, got = before(text), after(text)
        assert got == expected, f"{name} on {text!r}: was {expected!r}, is {got!r}"
    for before, after, more in FINAL:
        expected, got = before(text), after(text)
        if any(True for find in more for _ in find(text)):
            assert masks_at_least(expected, got), f"{text!r}: was {expected!r}, is {got!r}"
        else:
            assert got == expected, f"{text!r}: was {expected!r}, is {got!r}"


# --- Texts with a known shape -------------------------------------------------------------------

# Built from parts so that no realistic key is written in this file (push protection).
HEX = "0123456789abcdef"
ALNUM = "a1B2c3D4e5F6g7H8i9J0"
KNOWN_TOKENS = [
    "AKIA" + "IOSFODNN7EXAMPLE",
    "ASIA" + "IOSFODNN7EXAMPLE",
    "ghp_" + ALNUM * 2,
    "gho_" + ALNUM * 2,
    "github_pat_" + "11ABCDE_" + ALNUM * 2,
    "glpat-" + ALNUM,
    "xoxb-" + "1234-5678-" + ALNUM,
    "xapp-" + "1-A0-" + ALNUM,
    "sk-" + "proj-" + ALNUM * 2,
    "sk-ant-" + "api03-" + ALNUM * 2,
    "sk_live_" + ALNUM,
    "rk_test_" + ALNUM,
    "pk_live_" + ALNUM,
    "whsec_" + ALNUM,
    "AIza" + "SyA" + ALNUM * 2,
    "ya29." + "a0Af_" + ALNUM * 2,
    "kiqpat_" + ALNUM * 2,
    "kiqalr_" + ALNUM * 2,
    "kiqshr_" + ALNUM * 2,
    "SG." + ALNUM + "." + ALNUM * 2,
    "npm_" + ALNUM * 2,
    "hf_" + ALNUM * 2,
    "dop_v1_" + HEX * 4,
    "shpat_" + HEX * 2,
    "shpss_" + HEX * 2,
]
JWT = "eyJ" + "hbGciOiJIUzI1NiJ9" + ".eyJ" + "zdWIiOiIxMjM0NTYifQ" + ".SflKxwRJSMeKKF2QT4fwpM"
RANDOM_32 = "dGhpcyBpcyBhIHZlcnkgc2VjcmV0IHRva2VuIDEyMzQ1Njc4OTA"
RANDOM_40 = "wJalrXUtnFEMI/K7MDENG/" + "bPxRfiCYEXAMPLEKEY"
SECRETS = [
    *KNOWN_TOKENS,
    JWT,
    RANDOM_32,
    RANDOM_40,
    "Bearer " + ALNUM,
    "basic dXNlcjpwYXNzd29yZA==",
    "postgres://app:s3cr3t@db:5432/orders",
    "DB_PASSWORD=hunter2",
    "password: my secret pass",
    'api_key: "abc 123"',
    "'client-secret' = 'x y z'",
    "export API_TOKEN=a b c",
    "- token: abc def",
    "AccountKey=Zm9vYmFyYmF6==;EndpointSuffix=core.windows.net",
    "--password hunter2",
    "sshpass -p hunter2 ssh host",
    "redis-cli -h cache -a hunter2 get k",
    "curl -u admin:hunter2 https://x/",
    "mysql -uroot -phunter2 shop",
]
LINES = [
    "{}",
    "2027-01-04T10:12:13Z ERROR payment failed: {} (attempt 3)",
    'level=error msg="could not connect" detail={} pod=web-7d9f',
    "    at com.example.Service.call(Service.java:42) {}",
    "Warning  FailedMount  kubelet  MountVolume.SetUp failed: {}",
    '{{"ts": 1, "message": "{}", "level": "warn"}}',
    "env:\n  - name: X\n    value: {}\n  - name: Y",
    "{}\nnext line stays",
    "before stays\n{}",
    "\t{}  ",
    "prefix{}suffix",
    "a={} b={}",
]


def _placed() -> Iterator[str]:
    for secret in SECRETS:
        for line in LINES:
            yield line.format(secret, secret)


PEM_BODY = "\n".join(["MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7" + "VJTUt9Us8cKj"] * 3)
PEM_KINDS = ["", "RSA ", "EC ", "DSA ", "OPENSSH ", "ENCRYPTED ", "RSA  ", "rsa ", "X509 ", "A B "]


def _pem() -> Iterator[str]:
    for kind in PEM_KINDS:
        begin, end = f"-----BEGIN {kind}PRIVATE KEY-----", f"-----END {kind}PRIVATE KEY-----"
        whole = f"{begin}\n{PEM_BODY}\n{end}"
        yield whole
        yield f"key: |\n  {whole}\nafter"
        yield whole.replace("\n", "\\n")
        yield f"{whole}\n{whole}"
        yield f"{begin}\n{PEM_BODY}"  # cut short: no END
        yield f"{begin}\n{PEM_BODY}\n-----END {kind}PRIVATE KEY"
        yield f"{PEM_BODY}\n{end}"  # the END alone
        yield f"{end}\n{begin}\n{PEM_BODY}"
        yield f"{begin}\n{begin}\n{PEM_BODY}\n{end}\n{end}"
        yield f"{begin}{end}"
        yield f"{whole}\n{begin}\n{PEM_BODY}"  # one whole, then one cut short
        yield f"-----BEGIN {kind}PRIVATE KEY----\n{PEM_BODY}\n{end}"
        yield f"-----BEGIN {kind}PUBLIC KEY-----\n{PEM_BODY}\n-----END {kind}PUBLIC KEY-----"
        yield f"-----BEGIN CERTIFICATE-----\n{PEM_BODY}\n-----END CERTIFICATE-----\n{whole}"
        yield f"-----BEGIN {kind}PRIVATE KEY-----\n{PEM_BODY}\n-----END RSA PRIVATE KEY-----"


def _urls() -> Iterator[str]:
    schemes = ["http", "https", "postgres", "postgresql+asyncpg", "redis", "amqp", "mongodb+srv"]
    schemes += ["git+ssh", "a", "A1.b-c+d", "1http", "+http", ".x", "-", "_http", "héllo", "9"]
    users = ["app", "", "a.b", "user%40corp", "us er", "u/s", "u@x", "a:b"]
    passwords = ["s3cr3t", "", "p:w", "p@ss", "p/w", "p w", "p\tw", "pä55", "[REDACTED]", "x" * 40]
    hosts = ["db:5432/orders", "db", "", "10.0.0.5/x?sslmode=require", "[::1]:6379"]
    for scheme in schemes:
        for user in users:
            for password in passwords:
                host = hosts[(len(user) + len(password)) % len(hosts)]
                yield f"{scheme}://{user}:{password}@{host}"
        yield f"connecting to {scheme}://app:pw@db failed"
        yield f"jdbc:{scheme}://app:pw@db"
        yield f"url={scheme}://app:pw@db,{scheme}://app:pw2@db2"
        yield f"{scheme}://app@db"
        yield f"{scheme}://app:pw"
        yield f"{scheme}:/app:pw@db"
        yield f"{scheme}//app:pw@db"
        yield f"x{scheme}://{scheme}://app:pw@db"
        yield f"{scheme}://a:b@c://d:e@f"
        yield f"{scheme}://db:5432/path?to=a@b"
        yield f"({scheme}://app:pw@db)"
        yield f"_{scheme}://app:pw@db"
        yield f"é{scheme}://app:pw@db"
        yield f"a.{scheme}://app:pw@db"


NEAR_MISSES = [
    "",
    " ",
    "\n",
    "\n\n\n",
    "passwor=abc",
    "pass word=abc",
    "bypass=true",
    "compass: north",
    "tests passed: 5",
    "PATH=/usr/bin:/bin",
    "monkey: banana",
    "key: value",
    "the key=abc",
    "keys=abc",
    "a_key",
    "x.key = 1",
    "author: someone else",
    "authority: example.com",
    "authorization: Bearer short",
    "Authorization: Bearer",
    "bearer         ",
    "basic\n" + ALNUM,
    "secretName: db-creds",
    "secretName: db creds",
    "secretNames: db creds",
    "secretKeyRef: {name: db, key: password}",
    "imagePullSecrets: [regcred]",
    "imagePullSecret: reg cred",
    "tokenExpirationSeconds: 3600",
    "automountServiceAccountToken: false true",
    "topologyKey: kubernetes.io/hostname zone",
    "topologyKeys: a b",
    "password:",
    "password: ",
    "password:\n",
    "password:\n  nested value",
    "password:\n\n  a b\n",
    "password\n: a b",
    "password\n=\n a b",
    "password: [REDACTED]",
    "password: [REDACTED] and more",
    "password:[REDACTED] and more",
    "password: {a b}",
    "password: [a, b]",
    "password: |",
    "password: >\n  folded value",
    "password: 'a b' c",
    "password:'a b' c",
    'password: "a b',
    "password = a\tb",
    "password = a\rb",
    "password = a\x0bb",
    "password=  a   ",
    "  password=a b\n  token=c d\n",
    "\r\npassword=a b\r\n",
    "\n \n\t\n  password: a b",
    "export\n\nDB_PASS=a b",
    "export  DB_PASS = a b ",
    "exportDB_PASS=a b",
    "-\npassword: a b",
    "- - password: a b",
    "-- password: a b",
    "-password: a b",
    "x password: a b",
    "token:pass= a b",
    "token:pass=ab",
    "=pass: a b",
    "$pass=x",
    "a/pat=x y",
    "1pass=x",
    "spass=x",
    "com.pass=x",
    "pass.word=x",
    "pass1=x",
    "PAT=x",
    "sas: 'x y'",
    '"password" : "a\'b"',
    "'password': 'a\"b' ",
    '"password\': "a b',
    "password==a",
    "password=:a",
    "password=''",
    'password=""x',
    "password=a,b;c&d}e",
    "password=,",
    "a.password.b=x",
    "passwordpassword=x",
    "tokentokentoken token=x",
    "eyJ",
    "eyJabcde.abcde.abcd",
    "eyJabcd.abcde.abcde",
    "eyJabcde.abcde.abcde",
    "eyJabcde-eyJabcde.abcde.abcde",
    "eyJabc.eyJabcde.abcde.abcde.abcde",
    "xeyJabcde.abcde.abcde",
    "_eyJabcde.abcde.abcde",
    "-eyJabcde.abcde.abcde",
    "eyJabcde..abcde.abcde",
    "eyJabcde.abcde.abcde.eyJabcde.abcde.abcde",
    "AKIA" + "IOSFODNN7EXAMPL",
    "AKIA" + "IOSFODNN7EXAMPLEX",
    "xAKIA" + "IOSFODNN7EXAMPLE",
    "sk-short",
    "sk-" + "sk-" * 10,
    "SG." + ALNUM + "." + "short",
    "SG." + ALNUM + "-SG." + ALNUM + "." + ALNUM,
    "dop_v1_" + HEX * 3 + "g",
    "sha256:" + HEX * 4,
    "3f2a9c1b-8e5a-4f6d-7e8a-9b0c1d2e3f4a",
    "com.example.shop.PaymentServiceRequestHandlerFactoryBean2",
    RANDOM_32[:31],
    RANDOM_32 + "=",
    "=" + RANDOM_32,
    RANDOM_40[:39],
    RANDOM_40 + "/",
    "a" * 40,
    "mysql -p 3306",
    "mysql -p3306 x",
    "mysql -p=x",
    "mysql -p-x",
    "mysql -p[REDACTED]",
    "nc -lvp 4444 -e /bin/sh",
    "ssh -p 2222 root@10.0.0.4",
    "mkdir -p /tmp/.x",
    "curl -u admin https://x/",
    "curl -u=:pw x",
    "curl -u==:pw x",
    "curl -u =:pw x",
    "curl -u= :pw x",
    "curl -u ':pw'",
    "curl -u '':pw",
    "curl -u 'a':pw",
    "curl -u 'a:pw'",
    'curl --user=a:pw --proxy-user "b:pw"',
    "curl -ua:pw",
    "curl-u a:pw",
    "-u a:pw",
    "x -user a:pw",
    "redis-cli",
    "redis-cli -a",
    "redis-cli -a ",
    "redis-cli -a\n\npw",
    "redis-cli\n-a pw",
    "redis-cli -h r | grep -a pw",
    "redis-cli -h r; x -a pw",
    "redis-cli -h r & x -a pw",
    "redis-cli redis-cli -a pw -a pw2",
    "redis-cli -apw",
    "redis-cli -A pw",
    "xredis-cli -a pw",
    "redis-clix -a pw",
    "redis-cli sshpass -p pw -a pw2",
    "sshpass -p redis-cli -a x;redis-cli -a y",
    "sshpass -predis-cli -a pw",
    "sshpass -p x;redis-cli -a pw",
    "redis-cli -a x;redis-cli -a y",
    "redis-cli | redis-cli -a pw",
    "sshpass  -p",
    "sshpass -p\npw",
    "sshpass -ppw",
    "--password",
    "--password -x",
    "--password [REDACTED]",
    '--password "a b" c',
    "--password 'a b",
    '--password "a\nb"',
    "---password x",
    "x--password y",
    "(--token x)",
    "=--token x",
    "--token= x",
    "--secretName x",
    "-pass x",
    "--pass x",
    "--bypass x",
    "--key x",
    "--api-key x",
]


def _json_lines() -> Iterator[str]:
    for name in ["password", "api_key", "token", "secretName", "pat", "ssh_key", "note"]:
        for value in ["abc123", "a b c", "", "[REDACTED]", 'a"b', "a'b", "{x}"]:
            yield json.dumps({name: value, "region": "eu"})
            yield json.dumps({name: value}, indent=2)
            yield json.dumps([{"name": name, "value": value}])
            yield f"{name}: {value}"
            yield f"  {name} = {value}  # comment"
            yield f"{name}={value}"
            yield f"{name.upper()}='{value}'"
            yield f'"{name}":"{value}",'
            yield f"export {name.upper()}={value}"
            yield f"- {name}: {value}"
            yield f"--{name} {value}"
            yield f"--{name}={value}"


def _marked(test: Any) -> list[tuple[Any, ...]]:
    """The parameters of a parametrized test in ``tests/test_redaction.py``."""
    (mark,) = test.pytestmark
    return [case if isinstance(case, tuple) else (case,) for case in mark.args[1]]


def _other_tests() -> Iterator[str]:
    for test in (
        plain.test_redacts_secrets,
        plain.test_redacts_what_0_3_let_through,
        plain.test_keeps_what_a_diagnosis_needs,
        plain.test_sensitive_names,
        plain.test_non_sensitive_names,
        plain.test_more_sensitive_names,
        plain.test_names_that_only_look_sensitive,
    ):
        for case in _marked(test):
            yield case[0]
    yield "Error: connect ECONNREFUSED 10.0.0.5:5432 while reading DATABASE_URL"
    yield "redis://cache:pw123@redis:6379"
    yield "postgres://u:p@db/x"
    yield "KUBEIQ=" + KNOWN_TOKENS[16]
    yield "key " + KNOWN_TOKENS[17]
    # tests/test_runtime_alerts.py: secrets in command lines, and commands that have none
    for command in (
        "mysql -h db -uroot -phunter22 shop",
        "curl -u admin:hunter22 https://x/",
        "app --db-password hunter22 --port 80",
        "app --password='hunter 22x'",
        "sshpass -p hunter22 ssh x",
        "redis-cli -h r -a hunter22 get k",
        "sh -c 'export DB_PASS=hunter22; id'",
        "curl -H 'Authorization: Bearer hunter22hunter22' x",
        "env AWS_SECRET_ACCESS_KEY=hunter22hunter22 aws s3 ls",
        "psql postgres://app:hunter22@db/shop",
        "nc -lvp 4444 -e /bin/sh",
        "ssh -p 2222 root@10.0.0.4",
        "mkdir -p /tmp/.x",
    ):
        yield command
        yield f"Shell spawned (user=root command={command} pid=7)"


def known_texts() -> list[str]:
    texts = [*_other_tests(), *_placed(), *_pem(), *_urls(), *NEAR_MISSES, *_json_lines()]
    return list(dict.fromkeys(texts))


def test_known_texts_are_many() -> None:
    assert len(known_texts()) > 2000


@pytest.mark.parametrize("part", range(8))
def test_known_texts(part: int) -> None:
    for text in known_texts()[part::8]:
        same(text)


def test_secrets_stay_masked() -> None:
    """Not only equal to before: the secret is gone, wherever it stands in the line."""
    for secret in (*KNOWN_TOKENS, JWT, RANDOM_32, RANDOM_40):
        for line in LINES:
            if line == "prefix{}suffix":  # glued to other letters, it is no longer that token
                continue
            masked = new.redact(line.format(secret, secret))
            assert secret not in masked and MASK in masked, masked
    for kind in PEM_KINDS[:6]:
        whole = f"-----BEGIN {kind}PRIVATE KEY-----\n{PEM_BODY}\n-----END {kind}PRIVATE KEY-----"
        assert new.redact(f"before\n{whole}\nafter") == f"before\n{MASK}\nafter"


# --- Random mixes -------------------------------------------------------------------------------

# Characters that the patterns may take for another: spaces of every kind, and letters whose
# other case is an ASCII letter (U+017F is "s" and U+212A is "k" to a pattern that ignores case).
LONG_S, KELVIN, DOTTED_I, DOTLESS_I = "\u017f", "\u212a", "\u0130", "\u0131"
ODD = [
    char
    for char in map(chr, range(0x80, sys.maxunicode + 1))
    if char.isspace() or any(form.isascii() for form in (char.lower(), char.upper()))
]
EVERY = [*map(chr, range(0x80)), *ODD, "é", "ß", "Ω", "中", "\ud800", "😀", "\u200b"]

SPACE = [" ", " ", "  ", "\t", "\n", "\n", "\r\n", "\n  ", "\x0b", "\x0c", "\xa0", "\u2028"]
PUNCT = [":", "=", "/", "@", '"', "'", ",", ";", "&", "}", "{", "[", "]", "|", ">", "(", ")"]
PUNCT += ["#", "+", "-", ".", "_", "$", "\\", "?", "%", "<", "!", "*", "~", "`", "^"]
WORDS = ["a", "b", "x1", "Z", "9", "ab", "user", "value", "db", "0", "é"]
WORDS += [LONG_S, KELVIN, DOTTED_I, DOTLESS_I]
NAMES = ["password", "PASSWORD", "Password", "passwd", "pwd", "pass", "PASS", "sas", "pat", "PAT"]
NAMES += ["key", "KEY", "Key", "apikey", "api_key", "api-key", "API_KEY", "token", "Token"]
NAMES += ["secret", "SECRET", "auth", "author", "authorization", "authority", "Authorization"]
NAMES += ["secretName", "secretKeyRef", "configMapKeyRef", "secretRef", "topologyKey"]
NAMES += ["imagePullSecrets", "imagePullSecret", "tokenExpirationSeconds", "serviceAccountToken"]
NAMES += ["automountServiceAccountToken", "dsn", "cookie", "conn_str", "connstr", "signature"]
NAMES += ["connection-string", "credential", "private_key", "client-secret", "access_key"]
NAMES += ["passphrase", "DB_", "_URL", "bypass", "compass", "monkey", "export ", "export", "- "]
NAMES += [f"pa{LONG_S}{LONG_S}word", f"to{KELVIN}en", f"{LONG_S}ecret", f"{LONG_S}as"]
NAMES += [f"{KELVIN}ey", f"s{DOTLESS_I}gnature", f"cred{DOTTED_I}ential", "secretname"]
NAMES += ["TOPOLOGYKEY", MASK]
SEPARATORS = [":", "=", ": ", "= ", " : ", ":", "="] * 3

# The pieces each pattern is made of, by the name of the pattern in ``STEPS``.
POOLS: dict[str, list[str]] = {name: [] for name in [*TEXT_STEPS, *COMMAND_STEPS, "random"]}
POOLS["pem"] += ["-----BEGIN ", "-----END ", "PRIVATE KEY-----", "PRIVATE KEY", "-----", "RSA "]
POOLS["pem"] += ["-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----", "----", "-", "EC "]
POOLS["pem"] += ["-----BEGIN RSA PRIVATE KEY-----", "-----END EC PRIVATE KEY-----", "\n", "rsa "]
POOLS["pem"] += ["PUBLIC KEY-----", "BEGIN ", "END ", "PRIVATE ", "\n", "x", "MIIEow", "A", " "]
POOLS["pem"] += ["KEY", "é", PEM_BODY[:64], PEM_BODY[:31] + "/" + PEM_BODY[:32], "\\n", "\r\n"]
POOLS["pem"] += ["Proc-Type: 4,ENCRYPTED", "DEK-Info: AES-256-CBC,0123456789ABCDEF", MASK, "Xy8="]
POOLS["pem"] += ["\n", " ", "abcd", "-----BEGIN EC PRIVATE KEY-----", "-----END PRIVATE KEY-----"]
POOLS["url"] += ["http", "https", "postgres", "jdbc:", "redis", "://", "://", "://", ":", ":", "@"]
POOLS["url"] += ["@", "/", "//", "user", "p4ss", "host", "a.b", "git+", "+ssh", "1", "_", "?", "#"]
POOLS["url"] += [".", "-", "+", "é", " ", "\n", "A", "z9", LONG_S, KELVIN, "\t", "=", '"', "中"]
POOLS["url"] += ["%40", ":/", "[", "]"]
POOLS["authorization"] += ["Bearer", "bearer", "BEARER", "Basic", "basic", "Authorization:", " "]
POOLS["authorization"] += [" ", "  ", "\t", "\n", "abcdefgh", "abc", "dXNlcjpwYXNz", "=", "~", "+"]
POOLS["authorization"] += ["/", ".", "_", "-", "xbearer", "bearers", "Beare", f"ba{LONG_S}ic"]
POOLS["authorization"] += ["\xa0", ",", '"', "é", "1234567", "12345678"]
POOLS["jwt"] += ["eyJ", "eyJ", "eyJ", "hbGciOi", "abcde", "abcd", "abcdef", ".", ".", ".", "-", "_"]
POOLS["jwt"] += [
    "eyJhbGciOiJIUzI1",
    " ",
    "\n",
    "x",
    "9",
    "EyJ",
    "eyj",
    "é",
    "/",
    "=",
    "ey",
    "J",
    ":",
]
POOLS["known-token"] += ["AKIA", "ASIA", "ghp_", "gho_", "github_pat_", "glpat-", "xoxb-", "xapp-"]
POOLS["known-token"] += ["sk-", "rk-", "sk_live_", "pk_test_", "sk_", "live_", "whsec_", "AIza"]
POOLS["known-token"] += ["ya29.", "kiqpat_", "kiqalr_", "kiqshr_", "SG.", "npm_", "hf_", "dop_v1_"]
POOLS["known-token"] += ["shpat_", "shpss_", "A" * 16, "IOSFODNN7EXAMPLE", ALNUM, ALNUM[:8]]
POOLS["known-token"] += [ALNUM[:10], ALNUM * 2, HEX * 2, HEX * 3, HEX, ".", "-", "_", " ", "\n"]
POOLS["known-token"] += ["x", "9", "Z", "g", "=", "/", "é", ":", '"']
POOLS["line"] += [*NAMES, *SPACE * 3, *PUNCT, *WORDS, *SEPARATORS, "a b", "my secret pass"]
POOLS["line"] += ["x y z", '"a b"', "'a b'", "{a b}", "[a b]", "| a", "> a"]
POOLS["quoted"] += [*NAMES, *SPACE, *PUNCT, *WORDS, *['"', "'", '="', "='", ': "', ": '"] * 4]
POOLS["quoted"] += [":", "=", "a b", '"a b"', "'a b'", '\\"']
POOLS["pair"] += [*NAMES, *SPACE, *PUNCT, *WORDS, *SEPARATORS, '="', ":'", '="', ":'", "abc123"]
POOLS["pair"] += ["a,b", "a;b", "a&b", "a}b", "x=y"]
POOLS["flag"] += ["--", "-", "--", "-", " ", " ", " --", " -", '"', "'", "=", "(", ")", "\n", "\t"]
POOLS["flag"] += [*NAMES, *WORDS, '"a b"', "'a b'", "hunter2", "-x", "a)b", "é", "  ", ",", ";"]
POOLS["sshpass-redis"] += ["sshpass", "sshpass ", "SSHPASS ", " -p", "-p", " -p ", "-P ", "pw"]
POOLS["sshpass-redis"] += ["redis-cli", "redis-cli ", "REDIS-CLI ", "redis-cli", " -a", " -a "]
POOLS["sshpass-redis"] += ["-a", "-A ", "\n-a", "\t-a", "|", ";", "&", "\n", " ", " ", "  ", "x"]
POOLS["sshpass-redis"] += ["-h r", "get k", "é", "_", "-", ".", "-a-a", "redis", "-cli", "\r"]
POOLS["sshpass-redis"] += [f"{LONG_S * 2}hpa{LONG_S * 2} ", "xredis-cli", "redis-clix", "\xa0"]
POOLS["sshpass-redis"] += ["\u2028"]
POOLS["user"] += ["-u", " -u", " -u ", "--user", " --user", " --proxy-user", "\n-u", "\t--user"]
POOLS["user"] += ["-U", "=", "=", "==", " ", " ", "  ", ":", ":", ":", '"', "'", "admin", "pw", "a"]
POOLS["user"] += ["x:y", "\n", "=:", " =", "= ", "é", "/", "@", "-", "curl", "\xa0", "\u2028", ""]
POOLS["user"] += ["u", "--", "user"]
POOLS["mysql"] += [" -p", " -p", "\t-p", "\n-p", "-p", " -P", "3306", "1", ".", ":", "/", "1.2"]
POOLS["mysql"] += [" ", "  ", "\n", "x", "hunter2", "=", "-", MASK, "[", "9a", "a9", "é", "٣"]
POOLS["mysql"] += ["\xa0", "", "p"]
POOLS["random"] += [RANDOM_32, RANDOM_40, RANDOM_32[:31], RANDOM_32[:32], RANDOM_40[:39], "=", "=="]
POOLS["random"] += ["+", "/", "_", "-", " ", "\n", "a", "B", "7", HEX * 2, ALNUM, ALNUM * 2, ":"]
POOLS["random"] += ["aB3" * 11, "aB3+" * 10, "aB3/" * 10, string.ascii_letters + "0123456789"]
POOLS["random"] += ["é", "."]
ALL_PIECES = sorted({piece for pool in POOLS.values() for piece in pool} | set(SECRETS))
FOCUS: dict[str, list[str]] = {
    "line": ["line", "quoted", "pair", "redact", "redact_command"],
    "quoted": ["line", "quoted", "pair", "redact", "redact_command"],
    "pair": ["line", "quoted", "pair", "redact", "redact_command"],
    "random": ["redact", "redact_command"],
}


def mixes(pool: str, seed: int, count: int) -> Iterator[str]:
    """Short texts made of the pieces one pattern is built from, with now and then a piece of
    another pattern or any character at all."""
    rng = random.Random(f"{pool}/{seed}")  # noqa: S311
    pieces = POOLS[pool]
    for _ in range(count):
        parts = []
        for _ in range(rng.randint(1, 14)):
            roll = rng.random()
            if roll < 0.86:
                parts.append(rng.choice(pieces))
            elif roll < 0.93:
                parts.append(rng.choice(ALL_PIECES))
            elif roll < 0.97:
                parts.append(rng.choice(EVERY))
            else:
                parts.append(rng.choice(string.printable))
        yield "".join(parts)


MIXES = 700  # per pool and seed: 13 pools x 6 seeds x 700 = 54,600 texts


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("pool", list(POOLS))
def test_random_mixes(pool: str, seed: int) -> None:
    steps = FOCUS.get(pool, [pool, "redact", "redact_command"])
    for text in mixes(pool, seed, MIXES):
        same(text, steps)


@pytest.mark.parametrize("seed", range(4))
def test_random_mixes_of_everything(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311
    for _ in range(1500):
        same("".join(rng.choice(ALL_PIECES) for _ in range(rng.randint(1, 10))))


def test_every_character_next_to_a_secret() -> None:
    """A character must not change what is masked around it: before, inside and after."""
    for char in EVERY:
        for text in (
            f"{char}password=a b{char}c",
            f"pass{char}word: a b",
            f"x{char}pass = 'a{char}b'",
            f"{char}://u:p{char}w@h",
            f"ht{char}tp://u{char}:pw@h",
            f"bearer{char}abcdefgh{char}",
            f"{char}eyJabcde.abcde{char}.abcde.abcde.abcde",
            f"--token{char}x redis-cli{char}-a{char}pw -u{char}a:b -p{char}pw",
        ):
            same(text)


# --- Masking more ------------------------------------------------------------------------------

# What the additions change in the known texts: how many outputs are no longer what they were,
# by which additions found something in the text. A count that moves means masking changed.
DIFFERS: dict[str, int] = {
    "cut_private_keys": 50,
    "url_passwords_after_a_word": 144,
    "url_passwords_with_at": 48,
    "url_passwords_after_a_word + url_passwords_with_at": 20,
    "random_after_equals": 2,
    "option_passwords_inside_another": 4,
}


def test_what_differs_from_before() -> None:
    differs: Counter[str] = Counter()
    for text in known_texts():
        if new.redact_command(text) != old.redact_command(text):
            differs[" + ".join(sorted(added(text)))] += 1
    assert dict(differs) == DIFFERS


MARK = "\ue000"  # a character no pattern knows


@pytest.mark.parametrize("seed", range(3))
def test_a_marked_place_is_masked_wherever_it_moves(seed: int) -> None:
    """How an addition is applied: its places are found in the text as it came, the patterns
    then mask theirs and move everything, and the places are masked where they stand at the
    end. Whatever is marked is gone, and nothing the patterns hid comes back."""
    rng = random.Random(seed)  # noqa: S311

    def marked(text: str) -> list[tuple[int, int]]:
        return [(found.start(), found.end()) for found in re.finditer(f"{MARK}+", text)]

    for pool in POOLS:
        for text in mixes(pool, 100 + seed, 250):
            for _ in range(rng.randint(1, 3)):
                at = rng.randint(0, len(text))
                text = text[:at] + MARK * rng.randint(1, 12) + text[at:]
            before = new._redact(text, NEW_STEPS, [])
            after = new._redact(text, NEW_STEPS, [marked])
            assert MARK not in after and masks_at_least(before, after), (text, before, after)
            start = rng.randint(0, len(text))
            span = (start, rng.randint(start, len(text)))
            after = new._redact(text, NEW_STEPS, [lambda _, span=span: [span]])
            assert masks_at_least(before, after), (text, span, before, after)
            if span[1] > span[0]:
                assert MASK in after


@pytest.mark.parametrize("seed", range(3))
def test_a_marked_place_takes_the_whole_of_a_mask_it_cuts(seed: int) -> None:
    """The exact text, where the test above only asks that nothing hidden comes back. A place
    that starts or ends inside what a pattern masks takes that whole mask: no part of the word
    "[REDACTED]" is left over, and nothing after it goes that nobody marked."""

    def step(pattern: str) -> Callable[[str], list[tuple[int, int]]]:
        return lambda text: [found.span() for found in re.finditer(pattern, text)]

    steps = [step("a+"), step("b[^ ]*")]  # the second takes in masks of the first
    rng = random.Random(seed)  # noqa: S311
    cut = 0
    for _ in range(3000):
        runs = [rng.choice("aabbc  ") * rng.choice([1, 2, 14]) for _ in range(rng.randint(1, 9))]
        text = "".join(runs)
        starts = [rng.randrange(len(text)) for _ in range(rng.randint(1, 3))]
        marks = [(start, rng.randint(start + 1, len(text))) for start in starts]
        spans = [span for find in steps for span in find(text)]
        cut += any(start < end < stop for _, end in marks for start, stop in spans)
        after = new._redact(text, steps, [lambda _, marks=marks: marks])
        # The steps mask the same places in the text as it came: all of it is one union there.
        expected = new._masked(text, new._merged(marks + spans))
        assert re.sub(rf"(?:{re.escape(MASK)})+", MASK, after) == expected, (text, marks)
    assert cut > 500


def test_a_key_cut_short_that_ends_inside_another_secret() -> None:
    """The same with the patterns of the module: the lines of the key end at the "_", and the
    long random run they end in goes on after it."""
    text = f"x\n-----BEGIN PRIVATE KEY-----\n{RANDOM_32}_{RANDOM_32[::-1]} y"
    assert old.redact(text) == f"x\n-----BEGIN PRIVATE KEY-----\n{MASK} y"
    assert new.redact(text) == f"x\n{MASK} y"


# --- Names, objects, messages -------------------------------------------------------------------


def _names(seed: int, count: int) -> Iterator[str]:
    rng = random.Random(seed)  # noqa: S311
    pieces = [*NAMES, *WORDS, "_", "-", ".", "_", "-", ".", " ", "\n", ":", "=", "/", "$", "1"]
    for _ in range(count):
        yield "".join(rng.choice(pieces) for _ in range(rng.randint(1, 5)))


@pytest.mark.parametrize("seed", range(4))
def test_names(seed: int) -> None:
    for name in _names(seed, 3000):
        assert new.is_sensitive_name(name) == old.is_sensitive_name(name), name
        assert new.redact_env_value(name, "a b") == old.redact_env_value(name, "a b"), name
    for name in (*NAMES, *(case[0] for case in _marked(plain.test_sensitive_names))):
        for char in EVERY:
            for text in (char + name, name + char, name[:2] + char + name[2:]):
                assert new.is_sensitive_name(text) == old.is_sensitive_name(text), text


def _value(rng: random.Random, depth: int) -> Any:
    roll = rng.random()
    if depth > 3 or roll < 0.45:
        text = next(mixes(rng.choice(list(POOLS)), rng.randrange(10**6), 1))
        return json.dumps({rng.choice(NAMES): text}) if rng.random() < 0.1 else text
    if roll < 0.55:
        return rng.choice([None, True, 7, 1.5, "", "--password", "-p", "--token=x"])
    if roll < 0.75:
        return [_value(rng, depth + 1) for _ in range(rng.randint(0, 4))]
    keys = [*NAMES, "name", "value", "name", "value", "binaryData", "caBundle", "args", "env"]
    return {rng.choice(keys): _value(rng, depth + 1) for _ in range(rng.randint(0, 4))}


def at_least(before: Any, after: Any) -> bool:
    """``masks_at_least`` for a value that is not one string: the same shape, and each text in
    it the same or with more of it masked."""
    if isinstance(before, str) and isinstance(after, str):
        return after == before or masks_at_least(before, after)
    if isinstance(before, dict) and isinstance(after, dict):
        return list(before) == list(after) and all(at_least(before[k], after[k]) for k in before)
    if isinstance(before, list) and isinstance(after, list):
        return len(before) == len(after) and all(map(at_least, before, after))
    return bool(before == after) and type(before) is type(after)


@pytest.mark.parametrize("seed", range(4))
def test_objects_and_messages(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311
    for _ in range(400):
        value = _value(rng, 0)
        assert at_least(old.redact_object(value), new.redact_object(value)), value
        messages = [
            {"role": "user", "content": value if isinstance(value, str) else json.dumps(value)},
            {"role": "tool", "content": [{"type": "text", "text": str(value)}, {"type": "x"}]},
            {"role": "assistant", "content": None},
        ]
        assert at_least(old.redact_messages(messages), new.redact_messages(messages)), value


# --- What the rewrite relies on -----------------------------------------------------------------

ALL_CHARACTERS = "".join(map(chr, range(sys.maxunicode + 1)))


def _matching(pattern: str) -> set[str]:
    return set(re.findall(f"(?i){pattern}", ALL_CHARACTERS))


def test_what_the_lookaheads_rely_on() -> None:
    """The patterns ignore case, and to them some characters outside ASCII are ASCII letters
    (U+017F is "s", U+212A is "k"). A lookahead on a first letter may only turn away what the
    words behind it turn away, for every character there is; and the words a name is made of
    must be made of the characters of a name, or the name could not be taken whole."""
    words = new._SENSITIVE_KEY.split("(?=[acdpst])(?:")[1].split("))")[0].split("|")
    assert {"passw(?:or)?d", "token", "dsn", "conn[_-]?str"} <= set(words)
    assert _matching("[acdpst]") == _matching("|".join(sorted({word[0] for word in words})))
    names = new._NOT_SECRET.split("(?=[acist])(?:")[1].split(")(?!")[0].split("|")
    assert {"topologyKey", "authority"} <= set(names)
    assert _matching("[acist]") == _matching("|".join(sorted({name[0].lower() for name in names})))
    assert _matching("[ps]") == _matching("p|s")
    name_characters = _matching(new._WORD)
    letters = set(re.sub(r"[^a-z_-]", "", "".join(words))) | set("passpatkey")
    assert _matching("|".join(re.escape(letter) for letter in sorted(letters))) <= name_characters
