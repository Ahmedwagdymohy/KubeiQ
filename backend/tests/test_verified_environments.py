"""The verified environments page (ADR 0043) says only what a recorded run says."""

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]


def builder() -> ModuleType:
    spec = importlib.util.spec_from_file_location("verify_build", ROOT / "deploy/verify/build.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def record(**changes: object) -> dict[str, object]:
    base: dict[str, object] = {
        "name": "EKS, private",
        "date": "2027-01-10",
        "kubeiq": "0.7.0",
        "provider": "EKS",
        "kubernetes": "v1.33.1",
        "nodes": 3,
        "connection": "agent",
        "found": ["Cilium", "KubeiQ Agent"],
        "checks": {"connected": "ok", "investigation": "ok"},
        "passed": True,
        "note": "",
    }
    return base | changes


def test_the_page_is_what_the_records_say() -> None:
    build = builder()
    page = build.PAGE.read_text()
    assert build.render(page, build.load()) == page, "Run python3 deploy/verify/build.py"
    # Every row is a record, and the page claims nothing about a cloud without one.
    table = page.split(build.START)[1].split(build.END)[0]
    assert table.count("\n| ") - 1 == len(build.load())


def test_a_row_says_what_failed_and_cannot_carry_markup(tmp_path: Path) -> None:
    build = builder()
    failed = record(
        name="AKS | <b>x</b>",
        note="a\nnote",
        checks={"connected": "ok", "investigation": "failed"},
        passed=False,
    )
    (tmp_path / "b.json").write_text(json.dumps(failed))
    (tmp_path / "a.json").write_text(json.dumps(record(date="2027-02-01")))
    rows = build.table(build.load(tmp_path)).splitlines()
    assert len(rows) == 4 and "2027-02-01" in rows[2]  # newest first
    assert "**Failed:** investigation" in rows[3] and "AKS / (b)x(/b) (a note)" in rows[3]
    assert rows[3].count("|") == rows[0].count("|")
    assert "3 nodes" in rows[2] and "Cilium, KubeiQ Agent" in rows[2]
    assert build.table([]) == "No environment has a record yet."

    (tmp_path / "c.json").write_text(json.dumps({"name": "x"}))
    with pytest.raises(SystemExit, match="lacks"):
        build.load(tmp_path)
    with pytest.raises(SystemExit, match="markers"):
        build.render("no markers here", [])


def test_the_script_names_its_cluster_and_keeps_the_token_out() -> None:
    path = str(ROOT / "deploy/verify/record.sh")
    script = Path(path).read_text()
    bash = shutil.which("bash")
    assert bash
    assert subprocess.run([bash, "-n", path], check=False).returncode == 0  # noqa: S603
    # Never the current context, only reads, and the token is not in what it writes.
    assert 'kubectl --kubeconfig "$kubeconfig" --context "$context"' in script
    for verb in ("kubectl delete", "kubectl apply", "kubectl create", "k delete", "k apply"):
        assert verb not in script
    written = script.split('python3 - >"$file"')[1]
    assert "KUBEIQ_TOKEN" not in written
    missing = subprocess.run(  # noqa: S603
        [bash, path, "--url", "http://x"], capture_output=True, text=True, check=False
    )
    assert missing.returncode == 2 and "Missing --kubeconfig" in missing.stderr
