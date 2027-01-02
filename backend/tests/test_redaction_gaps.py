"""Secrets the frozen patterns let through, and that are masked now.

Each was found while the patterns were made linear, and each is masked on top of what the
patterns mask (``_MORE`` in the module), so nothing they hide can come back:
``tests/test_redaction_equivalence.py`` checks that on every text it has.
"""

import base64
import random
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from kubeiq.security.redaction import MASK, redact, redact_command, redact_object
from kubeiq.security.text import clean
from tests import redaction_frozen as old

# --- A private key cut short --------------------------------------------------------------------

LINE = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC/KcwggSjAgEAAoIB+QC7" + "VJTUt9Us8cKj"  # 64 characters
BODY = [LINE, LINE[::-1], LINE[7:] + LINE[:7], "Xy8Zq1w="]
KINDS = ["", "RSA ", "EC ", "OPENSSH ", "ENCRYPTED "]


def key(kind: str = "RSA ", end: str = "\n") -> str:
    lines = [f"-----BEGIN {kind}PRIVATE KEY-----", *BODY, f"-----END {kind}PRIVATE KEY-----"]
    return end.join(lines)


def shows_key(text: str) -> bool:
    """Eight characters in a row of any line of the key are too many."""
    return any(line[at : at + 8] in text for line in BODY[:3] for at in range(len(line) - 7))


def test_the_frozen_patterns_showed_a_key_cut_short() -> None:
    assert shows_key(old.redact(key()[:150])) and shows_key(old.redact(key()[150:]))


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("end", ["\n", "\r\n", "\\n", "\\r\\n", "\\\\n", " ", "\n    ", ""])
def test_a_key_cut_anywhere(kind: str, end: str) -> None:
    """Cut after any character, at the end (the END line is gone) or at the start (the BEGIN
    line is gone): nothing of the key is shown, and the text around it stays."""
    whole = key(kind, end)
    first = len(f"-----BEGIN {kind}PRIVATE KEY-----")
    for cut in range(first + len(end) + 1, len(whole) + 1):
        masked = redact(f"before the key\n{whole[:cut]}")
        assert masked.startswith(f"before the key\n{MASK}") and not shows_key(masked), (cut, masked)
        rest = masked.removeprefix(f"before the key\n{MASK}").lstrip("\r\n\\nr ")
        assert rest in f"-----END {kind}PRIVATE KEY-----", rest  # what is left of the END line
    if end == "":
        return  # without a break the first line of the key and the dashes are one run
    last = len(whole) - len(f"-----END {kind}PRIVATE KEY-----")
    for cut in range(last - len(end)):
        masked = redact(f"{whole[cut:]}\nafter the key")
        assert not shows_key(masked), (cut, masked)
        if not any(char.isalnum() for char in whole[cut:last].replace(end, "")):
            continue  # nothing of the key is left but its padding
        assert masked.endswith(f"{MASK}\nafter the key"), (cut, masked)
        head = masked.removesuffix(f"{MASK}\nafter the key")
        assert head.strip("\r\n\\nr ") == "" or cut < first, (cut, masked)  # or the rest of BEGIN


def test_a_key_cut_at_both_ends_of_a_log() -> None:
    text = f"{key()[100:]}\n2027-01-04 INFO started\nloading key\n{key('EC ')[:200]}"
    assert redact(text) == f"{MASK}\n2027-01-04 INFO started\nloading key\n{MASK}"


def test_a_whole_key_then_one_cut_short() -> None:
    assert redact(f"a\n{key()}\nb\n{key()[:99]}") == f"a\n{MASK}\nb\n{MASK}"
    assert redact(f"{key()[99:]}\nb\n{key()}\nc") == f"{MASK}\nb\n{MASK}\nc"


def test_an_encrypted_key_cut_short() -> None:
    head = "-----BEGIN RSA PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\n"
    head += "DEK-Info: AES-256-CBC,3F17F5316E2BAC89\n\n"
    for cut in (len(head) - 2, len(head) + 5, len(head) + 100):
        assert redact("x\n" + (head + "\n".join(BODY))[:cut]) == f"x\n{MASK}"


def test_a_key_in_a_yaml_block_or_a_json_string_cut_short() -> None:
    block = "data:\n  tls.key: |\n" + "\n".join(f"    {line}" for line in key().split("\n")[:3])
    assert redact(block) == f"data:\n  tls.key: {MASK}\n    {MASK}"  # "|" as before
    account = '{"type": "service_account", "private_key": "' + key("").replace("\n", "\\n")
    masked = redact(account[:200])
    assert masked == f'{{"type": "service_account", "private_key": "{MASK}'
    assert not shows_key(str(redact_object({"note": account[:200]})))


def test_a_key_cut_by_the_callers_that_cut_text() -> None:
    """``clean`` folds the text onto one line and cuts it: the END line is the first to go."""
    long = key().replace(LINE, "\n".join([LINE] * 8))  # about 700 characters
    for limit in (100, 300):
        masked = clean(f"could not load {long} from the mount", limit)
        assert masked == f"could not load {MASK}", masked
    assert not shows_key(redact(key()[:8192][:150])) and not shows_key(redact(key()[-150:]))


def test_a_key_that_an_older_version_masked_in_part() -> None:
    """Text stored by the frozen patterns has masks in the lines of the key."""
    stored = key()[:200].replace(LINE[:32], MASK).replace(LINE[::-1][34:], MASK)
    assert stored.count(MASK) == 2 and shows_key(stored)
    assert redact(f"x\n{stored}") == f"x\n{MASK}"


@pytest.mark.parametrize(
    "line",
    [
        'expected "-----BEGIN RSA PRIVATE KEY-----" in the first line of the file',
        "error: no -----END PRIVATE KEY----- line found",
        "the file must start with -----BEGIN PRIVATE KEY----- and hold one key",
        "-----BEGIN PRIVATE KEY----- is missing: check the secret tls-cert in shop",
        "-----BEGIN CERTIFICATE-----\n" + LINE + "\n-----END CERTIFICATE-----",
        "-----BEGIN PUBLIC KEY-----\n" + LINE,
        "-----BEGIN PRIVATE KEY-----\n-----END PRIVATE KEY",
    ],
)
def test_a_mention_of_a_key_is_not_a_key(line: str) -> None:
    assert redact(line) == line


def test_what_ends_a_key_cut_short() -> None:
    """The first word that is not a line of the key. One short word next to the lines goes
    with them (the last line of a key is short), and so does a word that ends the text."""
    start = f"-----BEGIN PRIVATE KEY-----\n{LINE}\n{LINE}"
    assert redact(f"{start}\n2027-01-04 INFO next line") == f"{MASK}-01-04 INFO next line"
    assert redact(f"{start}\nlevel=info next line") == f"{MASK}info next line"
    assert redact(f"{start}\n\nnext line here") == f"{MASK} line here"
    assert redact(f"{start}\n[info] next line") == f"{MASK}\n[info] next line"
    assert redact("see -----BEGIN PRIVATE KEY----- above") == f"see {MASK}"


# --- A URL with credentials, right after a word -------------------------------------------------


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        ("url=_http://app:hunter2@db", f"url=_http://app:{MASK}@db"),
        ("DB_http://app:hunter2@db:5432/x", f"DB_http://app:{MASK}@db:5432/x"),
        ("连接到postgres://app:hunter2@db 失败", f"连接到postgres://app:{MASK}@db 失败"),
        ("verbindeüberamqp://app:hunter2@mq", f"verbindeüberamqp://app:{MASK}@mq"),
        (
            "接続先はredis://cache:hunter2@redis:6379",
            f"接続先はredis://cache:{MASK}@redis:6379",
        ),
        ("retry 3x1http://app:hunter2@db", f"retry 3x1http://app:{MASK}@db"),
        ("see ://app:hunter2@db", f"see ://app:{MASK}@db"),
        ("é://app:hunter2@db", f"é://app:{MASK}@db"),
        ("9://app:hunter2@db", f"9://app:{MASK}@db"),
        ("_a://u:p@h and _b://v:q@i", f"_a://u:{MASK}@h and _b://v:{MASK}@i"),
        ("_http://app:p:w@db", f"_http://app:{MASK}@db"),
    ],
)
def test_a_url_right_after_a_word(text: str, masked: str) -> None:
    assert old.redact(text) == text  # shown before
    assert redact(text) == masked


@pytest.mark.parametrize(
    "text",
    [
        "_http://db:5432/orders",
        "_http://app@db/orders",
        "_http://app:hunter2",
        "_http:/app:pw@db",
        "see _http://example.com/a:b@c",
        "é://host:8080/path?user=a@b",
        "git@github.com:org/repo.git",
        "image: registry.example.com:5000/team/app:1.2@sha256:" + "0123456789abcdef" * 4,
    ],
)
def test_a_url_without_a_password_stays(text: str) -> None:
    assert redact(text) == text


# --- Forty random characters right after "=" ----------------------------------------------------

AWS_SECRET = "wJalrXUtnFEMI/K7MDENG/" + "bPxRfiCYEXAMPLEKEY"  # the example in the AWS documents
OTHER_SECRET = "Zx9+Qw3/Lm7Tr2Vb8Nc4+Hy6Kd1Pf5Gj0Su/" + "Ea3W"
HEX_40 = "3f2a9c1b8e5a4f6d7e8a9b0c1d2e3f4a5b6c7d8e"


@pytest.mark.parametrize("secret", [AWS_SECRET, OTHER_SECRET])
@pytest.mark.parametrize(
    "line",
    [
        "AWS_SK={}",
        "detail={} pod=web-7d9f",
        "level=error msg=denied sk={}",
        "export S3_SK={}",
        "sk={}\n",
        "x=={}",
        "https://s3.example.com/bucket/obj?X-Amz-Sig={}&x=1",
        "--set aws.sk={},region=eu",
        'env: ["SK={}"]',
        "a=1 b={} c=3",
    ],
)
def test_forty_random_characters_after_equals(line: str, secret: str) -> None:
    text = line.format(secret)
    assert secret in old.redact(text)  # shown before
    masked = redact(text)
    assert secret not in masked and masked == text.replace(f"={secret}", f"={MASK}")


def test_after_a_space_or_a_colon_it_was_masked_already() -> None:
    for text in (f"sk {AWS_SECRET}", f"sk:{AWS_SECRET}", f"sk: {AWS_SECRET}", f'sk="{AWS_SECRET}"'):
        assert redact(text) == old.redact(text) == text.replace(AWS_SECRET, MASK)


@pytest.mark.parametrize(
    "text",
    [
        f"commit={HEX_40}",
        f"sha1={HEX_40.upper()}",
        "image=registry.example.com/team/app@sha256:" + HEX_40 + HEX_40[:24],
        "path=/var/lib/kubelet/pods/volumes/kubernetes/io",
        "path=/var/lib/kubelet/pods/Volumes/Kubernetes/v1",
        "dir=/home/runner/work/project/project/src/main",
        "name=prometheus-kube-prometheus-stack-operator",
        "selector=app/kubernetes/io/name/ingress/nginx/x",
        "class=com/example/shop/PaymentServiceHandler/V2",
        "word=" + "a" * 40,
        "word=" + "aB3" * 13 + "a",
        f"sk={AWS_SECRET[:39]}",
        f"sk={AWS_SECRET}x",
        f"sk={AWS_SECRET}=",
        f"data={AWS_SECRET}{AWS_SECRET}",
    ],
)
def test_what_is_not_random_stays_after_equals(text: str) -> None:
    """Hex, paths, names and anything that is not exactly 40 characters: as after a space."""
    assert redact(text) == old.redact(text) == text
    spaced = text.replace("=", " ", 1)
    assert redact(spaced) == spaced


# --- sshpass inside a redis-cli command, and the other way round --------------------------------


@pytest.mark.parametrize(
    ("command", "before", "masked"),
    [
        (
            "redis-cli -h r sshpass -p hunter2 -a s3cret get k",
            f"redis-cli -h r sshpass -p hunter2 -a {MASK} get k",
            f"redis-cli -h r sshpass -p {MASK} -a {MASK} get k",
        ),
        (
            "sshpass -p redis-cli -a s3cret",
            f"sshpass -p {MASK} -a s3cret",
            f"sshpass -p {MASK} -a {MASK}",
        ),
        (
            "sshpass -p hunter2;redis-cli -h r -a s3cret",
            f"sshpass -p {MASK} -h r -a s3cret",
            f"sshpass -p {MASK} -h r -a {MASK}",
        ),
        (
            "redis-cli -a hunter2;redis-cli -a s3cret",
            f"redis-cli -a {MASK} -a s3cret",
            f"redis-cli -a {MASK} -a {MASK}",
        ),
        (
            "sshpass -p sshpass -p hunter2 ssh host",
            f"sshpass -p {MASK} -p hunter2 ssh host",
            f"sshpass -p {MASK} -p {MASK} ssh host",
        ),
        (
            "redis-cli -h a redis-cli -h b sshpass -p hunter2 ssh x -a s3cret",
            f"redis-cli -h a redis-cli -h b sshpass -p hunter2 ssh x -a {MASK}",
            f"redis-cli -h a redis-cli -h b sshpass -p {MASK} ssh x -a {MASK}",
        ),
    ],
)
def test_one_option_inside_the_command_of_another(command: str, before: str, masked: str) -> None:
    assert old.redact_command(command) == before
    assert redact_command(command) == masked
    text = f"Shell spawned (user=root command={command} pid=7)"
    assert "hunter2" not in redact_command(text) and "s3cret" not in redact_command(text)


@pytest.mark.parametrize(
    "command",
    [
        "redis-cli -h r get k",
        "redis-cli -h r | grep -a pattern",
        "redis-cli -h r; tar -a -cf x.tar .",
        "sshpass -e ssh host",
        "ssh -p 2222 root@10.0.0.4",
        "echo sshpass redis-cli",
        "xredis-cli -a word",
    ],
)
def test_commands_without_those_passwords_stay(command: str) -> None:
    assert redact_command(command) == old.redact_command(command) == command


def test_only_command_lines_are_read_for_options() -> None:
    line = "redis-cli -h r sshpass -p hunter2 -a s3cret"
    assert redact(line) == old.redact(line) == line


# --- What is not a secret stays -----------------------------------------------------------------

BACKEND = Path(__file__).parent.parent
ORDINARY = BACKEND / "tests/fixtures/redaction/ordinary.txt"
# Masked in ``ordinary.txt`` though no secret: a commit and a build tag glued to a name in
# capitals, and half of an integrity hash. The frozen patterns mask the same three. A count
# that grows means something ordinary is newly taken for a secret: look before raising it.
ORDINARY_LINES_MASKED = 3


def test_ordinary_output_is_masked_no_more_than_before() -> None:
    """Pod logs, kubectl output, events, a manifest and an environment, with no secret."""
    lines = ORDINARY.read_text().splitlines()
    assert len(lines) > 200
    masked = [line for line in lines if MASK in redact_command(line)]
    assert len(masked) == ORDINARY_LINES_MASKED, masked
    for text in (*lines, ORDINARY.read_text()):
        assert redact_command(text) == old.redact_command(text), text


def test_the_files_of_the_repository_are_masked_as_before() -> None:
    """The example workloads, the deploy files and the fixtures of other tests, line by line
    and whole: what was added to the frozen patterns finds nothing in them."""
    kinds = {".yaml", ".yml", ".json", ".txt", ".md", ".sh", ".tf", ""}
    folders = [BACKEND.parent / "examples", BACKEND.parent / "deploy", BACKEND / "tests/fixtures"]
    files = [
        path
        for folder in folders
        for path in sorted(folder.rglob("*"))
        if path.is_file() and path.suffix in kinds
    ]
    if not (BACKEND.parent / "examples").is_dir():
        pytest.skip("only the backend is here")
    assert len(files) > 50
    differ = []
    for path in files:
        text = path.read_text(errors="replace")
        differ += [
            (path.name, piece[:120])
            for piece in (text, *text.splitlines())
            if redact_command(piece) != old.redact_command(piece)
        ]
    assert differ == []


PARTS = (
    "usr var lib home opt etc app src main java com example shop Service Handler Factory".split()
)
PARTS += (
    "Release Build Assets Plugins Projects Users Library Docker Volumes Kubernetes kubelet".split()
)
PARTS += "pods overlay data cache tmp logs static v1 v2 amd64 py312 Team7 App2 Shop42 Qt5".split()
PATHS_MASKED = 2  # of 2,000 paths of 40 characters; the same paths are masked after a space


def test_names_paths_and_digests_after_equals() -> None:
    """Forty characters that are not a secret are masked after "=" exactly when they are
    after a space, and random ones nearly always."""
    rng = random.Random(7)  # noqa: S311

    def some(make: Callable[[], str]) -> Iterator[str]:
        found = 0
        while found < 2000:
            value = make()
            if len(value) == 40:
                found += 1
                yield value

    def masked(text: str) -> bool:
        return MASK in redact(text)

    families: dict[str, Callable[[], str]] = {
        "path": lambda: "".join("/" + rng.choice(PARTS) for _ in range(rng.randint(5, 12))),
        "name": lambda: "-".join(rng.choice(PARTS).lower() for _ in range(rng.randint(4, 9))),
        "hex": lambda: f"{rng.getrandbits(160):040x}",
    }
    count = dict.fromkeys(families, 0)
    for family, make in families.items():
        for value in some(make):
            assert masked(f"detail={value} pod=web") == masked(f"detail {value} pod=web"), value
            assert not masked(f"detail={value} pod=web") or family == "path"
            count[family] += masked(f"detail={value} pod=web")
    assert count == {"path": PATHS_MASKED, "name": 0, "hex": 0}
    secrets = [base64.b64encode(rng.randbytes(30)).decode() for _ in range(2000)]
    assert sum(masked(f"detail={secret} pod=web") for secret in secrets) > 1980
    assert sum(MASK in old.redact(f"detail={secret} pod=web") for secret in secrets) < 1600


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("http://app:p@ss@db:80/x", "http://app:[REDACTED]@db:80/x"),
        ("url=_http://app:p@s@s@db", "url=_http://app:[REDACTED]@db"),
        ("://app:p@ss@db", "://app:[REDACTED]@db"),
        # One "@", or one that is not part of the address: as before.
        ("http://app:pw@db and me@example.com", "http://app:[REDACTED]@db and me@example.com"),
        ("http://app:pw@db/me@example.com", "http://app:[REDACTED]@db/me@example.com"),
        ('"http://app:pw@db","me@example.com"', '"http://app:[REDACTED]@db","me@example.com"'),
        ("http://db:80/me@example.com", "http://db:80/me@example.com"),
    ],
)
def test_a_url_password_with_an_at_sign_is_masked_whole(text: str, shown: str) -> None:
    assert redact(text) == shown
