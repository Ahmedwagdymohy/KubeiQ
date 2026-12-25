"""The vendor's signing tool."""

import stat
from pathlib import Path

import pytest

import license_tool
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
