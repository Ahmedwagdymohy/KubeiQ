"""The vendor's signing tool."""

import json
import os
import stat
import subprocess
import time
from datetime import date
from pathlib import Path

import pytest

import license_tool
from kubeiq.auth import plans
from kubeiq_ee.licensing.token import decode

SIGN = ["--customer", "Acme", "--plan", "enterprise", "--users", "50", "--projects", "unlimited"]


@pytest.fixture(autouse=True)
def _passphrase(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(license_tool, "_passphrase", lambda _: "a long passphrase")


def keygen(out: Path, *extra: str) -> int:
    return license_tool.main(["keygen", "--key-id", "k1", "--out", str(out), *extra])


def sign(key: Path, *extra: str) -> int:
    base = ["sign", "--key-id", "k1", "--private-key", str(key), *SIGN, "--clusters", "10"]
    return license_tool.main([*base, *extra])


def test_a_new_key_pair_signs_a_license(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    key = tmp_path / "key.pem"
    assert keygen(key) == 0
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    assert b"ENCRYPTED" in key.read_bytes()
    line = capsys.readouterr().out.strip()  # what goes into TRUSTED_KEYS
    trusted = {line.split('"')[1]: line.split('"')[3]}

    assert sign(key, "--days", "30") == 0
    out = capsys.readouterr()
    found = decode(out.out, trusted)
    assert (found.plan, found.limits.projects, found.limits.clusters) == ("enterprise", None, 10)
    assert (found.expires - found.issued).days == 30
    assert "sso" in found.features
    assert "not in TRUSTED_KEYS" in out.err


def test_mistakes_are_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    key = tmp_path / "key.pem"
    assert keygen(key, "--no-passphrase") == 0
    before = key.read_bytes()
    assert keygen(key) == 1  # never overwritten
    assert key.read_bytes() == before
    assert sign(key, "--expires", "2020-01-01") == 1
    assert sign(tmp_path / "missing.pem", "--days", "30") == 1
    monkeypatch.setattr(license_tool, "TRUSTED_KEYS", {"k1": "another public key"})
    assert sign(key, "--days", "30") == 1
    assert "is not the key k1 that KubeiQ trusts" in capsys.readouterr().err

    (tmp_path / "repo" / ".git").mkdir(parents=True)
    inside = tmp_path / "repo" / "key.pem"
    assert keygen(inside) == 1
    assert not inside.exists()


def trust(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> dict[str, str]:
    """What keygen printed, pasted into TRUSTED_KEYS as the vendor does once."""
    line = capsys.readouterr().out.strip()
    trusted = {line.split('"')[1]: line.split('"')[3]}
    monkeypatch.setattr(license_tool, "TRUSTED_KEYS", trusted)
    return trusted


def test_a_customer_and_a_plan_are_enough(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    key = tmp_path / "key.pem"
    assert keygen(key) == 0
    trusted = trust(monkeypatch, capsys)
    monkeypatch.setenv("KUBEIQ_LICENSE_PRIVATE_KEY", str(key))

    assert license_tool.main(["sign", "--customer", " Acme GmbH ", "--plan", "pro"]) == 0
    out = capsys.readouterr()
    found = decode(out.out, trusted)  # the key id was found from the key file
    assert (found.customer, found.plan) == ("Acme GmbH", "pro")
    assert found.limits == plans.get("pro").limits  # the plan's own
    assert set(found.features) == plans.flags("pro")
    assert found.expires == license_tool._later(found.issued, 12)
    assert f"valid until {found.expires}" in out.err

    extra = ["--plan", "enterprise", "--months", "1", "--clusters", "200", "--feature", "x-ray"]
    assert license_tool.main(["sign", "--customer", "Big", *extra]) == 0
    found = decode(capsys.readouterr().out, trusted)
    assert (found.limits.clusters, found.limits.projects) == (200, None)
    assert "x-ray" in found.features and "audit-export" in found.features
    assert found.expires == license_tool._later(found.issued, 1)


def test_months_end_on_a_real_day() -> None:
    assert license_tool._later(date(2027, 1, 31), 1) == date(2027, 2, 28)
    assert license_tool._later(date(2027, 11, 15), 3) == date(2028, 2, 15)
    assert license_tool._later(date(2028, 2, 29), 12) == date(2029, 2, 28)


def test_a_key_nobody_trusts_signs_only_when_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    key = tmp_path / "key.pem"
    assert keygen(key, "--no-passphrase") == 0
    capsys.readouterr()
    base = ["sign", "--customer", "Acme", "--plan", "pro"]
    assert license_tool.main(base) == 1  # no key file named anywhere
    assert "KUBEIQ_LICENSE_PRIVATE_KEY" in capsys.readouterr().err
    assert license_tool.main([*base, "--private-key", str(key)]) == 1
    assert "not one of the keys in TRUSTED_KEYS" in capsys.readouterr().err
    assert license_tool.main([*base, "--private-key", str(key), "--key-id", "next"]) == 0
    assert "not in TRUSTED_KEYS yet" in capsys.readouterr().err


def test_the_ledger_lists_what_was_issued_and_never_the_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    key = tmp_path / "key.pem"
    assert keygen(key) == 0
    trust(monkeypatch, capsys)
    ledger = tmp_path / "issued.jsonl"
    base = ["sign", "--private-key", str(key), "--plan", "pro", "--ledger", str(ledger)]
    for customer in ("Acme", "Globex"):
        assert license_tool.main([*base, "--customer", customer]) == 0
    token = capsys.readouterr().out.split()[-1]
    lines = [json.loads(line) for line in ledger.read_text().splitlines()]
    assert [(line["customer"], line["plan"], line["key_id"]) for line in lines] == [
        ("Acme", "pro", "k1"),
        ("Globex", "pro", "k1"),
    ]
    assert stat.S_IMODE(ledger.stat().st_mode) == 0o600
    assert token.split(".")[3] not in ledger.read_text()  # no signature: nothing here is a key

    (tmp_path / "repo" / ".git").mkdir(parents=True)
    inside = ["--ledger", str(tmp_path / "repo" / "issued.jsonl")]
    assert license_tool.main([*base, "--customer", "Initech", *inside]) == 1
    assert "outside it" in capsys.readouterr().err


def test_the_one_line_script_issues_a_key(tmp_path: Path) -> None:
    """The real thing, as the vendor runs it: under a minute, the key alone on standard output."""
    key = tmp_path / "key.pem"
    assert keygen(key, "--no-passphrase") == 0
    script = Path(license_tool.__file__).with_name("issue-license.sh")
    env = {k: v for k, v in os.environ.items() if not k.startswith("KUBEIQ_LICENSE")}

    usage = subprocess.run(["/bin/sh", str(script)], env=env, capture_output=True, text=True)  # noqa: S603
    assert usage.returncode == 2 and "issue-license.sh pro" in usage.stdout
    no_key = subprocess.run(  # noqa: S603
        ["/bin/sh", str(script), "pro", "Acme GmbH"], env=env, capture_output=True, text=True
    )
    assert no_key.returncode == 2 and "KUBEIQ_LICENSE_PRIVATE_KEY" in no_key.stderr

    started = time.monotonic()
    done = subprocess.run(  # noqa: S603
        ["/bin/sh", str(script), "pro", "Acme GmbH", "1", "--key-id", "next"],
        env=env | {"KUBEIQ_LICENSE_PRIVATE_KEY": str(key)},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    assert time.monotonic() - started < 60
    assert done.stdout.startswith("kql1.next.") and len(done.stdout.split()) == 1
    assert "Pro for Acme GmbH, valid until" in done.stderr
