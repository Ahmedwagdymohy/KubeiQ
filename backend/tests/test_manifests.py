"""The manifest check: what the scanners may do, what their answers become, and who may ask.

The Trivy report is the output of Trivy 0.75.0 on ``fixtures/security/manifests``. KubeLinter's is
written after its documentation, not recorded.
"""

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kubeiq.core import manifest_checks
from kubeiq.core.config import get_settings
from kubeiq.products.security import api as security_api
from kubeiq.products.security import confine, kubelinter, manifests, merge, runner, tools
from kubeiq.products.security.models import ScanResult
from tests.test_security import CLUSTER, _viewer

FIXTURES = Path(__file__).parent / "fixtures" / "security"
SOURCE = FIXTURES / "manifests"
DEPLOYMENT = (SOURCE / "web.yaml").read_text()


# --- isolation ----------------------------------------------------------------------------------

PROBE = """
import socket, sys
def attempt(name, action):
    try:
        action()
        print(name, "yes", flush=True)
    except OSError:
        print(name, "no", flush=True)
inside, outside, work = sys.argv[1:]
attempt("inside", lambda: open(inside).read())
attempt("random", lambda: open("/dev/urandom", "rb", 0).read(1))
attempt("outside", lambda: open(outside).read())
attempt("dots", lambda: open(inside + "/../../outside/secret").read())
attempt("write-work", lambda: open(work + "/x", "w"))
attempt("write-input", lambda: open(inside, "w"))
attempt("write-outside", lambda: open(outside, "w"))
def reach(family, address):
    s = socket.socket(family)
    s.settimeout(1)
    s.connect(address)
attempt("network", lambda: reach(socket.AF_INET, ("127.0.0.1", int(open(work + "/port").read()))))
attempt("large", lambda: open(work + "/large", "wb", 0).write(bytes(3 * 1024 * 1024)) == 1 / 1)
"""


def test_confined_program_reaches_only_its_folders(tmp_path: Path) -> None:
    import socket

    for name in ("in", "outside", "work"):
        (tmp_path / name).mkdir()
    (tmp_path / "in" / "a.yaml").write_text("a")
    (tmp_path / "outside" / "secret").write_text("s")
    (tmp_path / "in" / "probe.py").write_text(PROBE)
    listener = socket.create_server(("127.0.0.1", 0))
    (tmp_path / "work" / "port").write_text(str(listener.getsockname()[1]))
    python = os.path.realpath(sys.executable)
    command = [
        *(sys.executable, "-I", confine.__file__, "--read", str(tmp_path / "in")),
        *("--read", os.path.realpath(sys.base_prefix), "--write", str(tmp_path / "work")),
        *("--memory-mb", "1024", "--seconds", "20", "--file-mb", "1", "--"),
        *(python, "-I", str(tmp_path / "in" / "probe.py"), str(tmp_path / "in" / "a.yaml")),
        *(str(tmp_path / "outside" / "secret"), str(tmp_path / "work")),
    ]
    done = subprocess.run(command, capture_output=True, text=True, timeout=30)  # noqa: S603
    listener.close()
    if done.returncode == confine.CANNOT_CONFINE:
        assert done.stdout == ""  # it did not start
        pytest.skip("This machine cannot isolate a program")
    answers = dict(line.split() for line in done.stdout.splitlines())
    ended = f"code {done.returncode}: {done.stderr}"
    assert answers.pop("inside", None) == answers.pop("write-work", None) == "yes", ended
    assert answers.pop("random") == "yes"  # without it some programs do not start
    assert (tmp_path / "work" / "large").stat().st_size <= 1024 * 1024
    answers.pop("large", None)  # ended by a signal or an error, depending on the system
    assert set(answers.values()) == {"no"}, answers
    assert (tmp_path / "outside" / "secret").read_text() == "s"


def test_nothing_starts_when_it_cannot_be_confined(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[Any] = []
    monkeypatch.setattr(confine.os, "execv", lambda *a: started.append(a))
    monkeypatch.setattr(confine, "limits", lambda *_: None)
    monkeypatch.setattr(confine.sys, "platform", "plan9")
    options = ["--memory-mb", "1", "--seconds", "1", "--file-mb", "1", "--", "/bin/true"]
    assert confine.main(options) == confine.CANNOT_CONFINE and started == []


def test_what_the_scanner_is_started_with(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "do-not-pass")
    env = manifests._environment(tmp_path)
    assert set(env) == {"PATH", "HOME", "TMPDIR", "GOMEMLIMIT", "GOMAXPROCS"}
    assert os.listdir(env["PATH"]) == []  # no program to start: git, sh, helm
    command = manifests.trivy_command(Path("/t"), Path("/in"), tmp_path / "o", ["kubernetes"])
    at = command.index("--config")
    assert command[at : at + 4] == ["--config", "", "--ignorefile", ""]
    assert {"--skip-check-update", "--skip-version-check", "--disable-telemetry"} <= set(command)


# --- running ------------------------------------------------------------------------------------


@pytest.fixture
def scanner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Trivy that answers with a report, or whatever ``state`` says."""
    monkeypatch.setattr(get_settings(), "data_dir", str(tmp_path / "data"), raising=False)
    monkeypatch.setattr(tools, "home", lambda: tmp_path / "scanners")
    binary = tmp_path / "trivy"
    binary.write_text("")
    monkeypatch.setattr(tools, "resolve", lambda _: binary)
    state: dict[str, Any] = {"report": {"Results": []}, "code": 0, "log": "", "seen": []}

    def answer(command: list[str]) -> None:
        source = Path(command[command.index("--read") + 1])
        state["seen"].append(
            {str(p.relative_to(source)): p.read_text() for p in source.rglob("*") if p.is_file()}
        )
        state["command"] = command
        if not state.get("slow") and (report := state["report"]) is not None:
            text = json.dumps(report(source) if callable(report) else report)
            Path(command[command.index("--output") + 1]).write_text(text)

    async def fake(
        command: list[str], env: dict[str, str], seconds: float, cwd: Path, stdout: Any
    ) -> tuple[int, str]:
        answer(command)
        if state.get("slow"):
            raise TimeoutError
        return state["code"], state["log"]

    monkeypatch.setattr(runner, "run_process", fake)
    state["work"] = tmp_path / "scanners" / "work"
    return state


def _recorded(source: Path | None = None) -> dict[str, Any]:
    report: dict[str, Any] = json.loads((FIXTURES / "trivy-config.json").read_text())
    return report


def _archive(tmp_path: Path) -> bytes:
    return Path(shutil.make_archive(str(tmp_path / "up"), "zip", SOURCE)).read_bytes()


def test_findings_name_the_object_the_file_and_the_line(
    scanner: dict[str, Any], tmp_path: Path
) -> None:
    scanner["report"] = _recorded()
    report = asyncio.run(manifests.scan("up.zip", _archive(tmp_path)))
    found = {(f.file, f.target.kind, f.target.name, f.title): f for f in report.findings}
    privileged = found["web.yaml", "Deployment", "web", "Privileged"]
    assert privileged.line and "privileged: true" in "\n".join(
        DEPLOYMENT.splitlines()[privileged.line - 1 : privileged.line + 8]
    )
    assert privileged.target.namespace == "shop"
    assert ("chart/templates/api.yaml", "Deployment", "shop-api") in {k[:3] for k in found}
    assert ("infra/main.tf", "Terraform", "aws_db_instance.db") in {k[:3] for k in found}
    assert {f.category for f in report.findings if f.file == "infra/main.tf"} == {"infrastructure"}
    assert report.checked == 3
    assert [(n.file, n.reason[:14]) for n in report.not_checked] == [
        ("notes.yaml", "Not recognised")
    ]
    assert list(scanner["work"].iterdir()) == []  # nothing is kept


def test_no_source_and_no_secret_in_the_answer(scanner: dict[str, Any], tmp_path: Path) -> None:
    recorded = _recorded()
    assert "tf-example-password" in json.dumps(recorded)  # the scanner repeats the lines
    recorded["Results"][0]["Misconfigurations"][0]["Message"] = "password: tf-example-password"
    scanner["report"] = recorded
    report = asyncio.run(manifests.scan("up.zip", _archive(tmp_path)))
    assert "tf-example-password" not in report.model_dump_json()


def test_results_from_outside_the_upload_are_dropped(scanner: dict[str, Any]) -> None:
    wrong = {"ID": "X-1", "Title": "Outside", "Severity": "HIGH", "Status": "FAIL"}
    scanner["report"] = {
        "Results": [
            {"Target": t, "Type": "terraform", "Misconfigurations": [wrong]}
            for t in ("../mod/main.tf", "/etc/main.tf", "main.tf")
        ]
    }
    report = asyncio.run(manifests.scan("main.tf", b'module "x" { source = "../mod" }'))
    assert [f.file for f in report.findings] == ["main.tf"]


def test_modules_that_were_not_loaded_are_said(scanner: dict[str, Any]) -> None:
    scanner["log"] = (
        'ERROR\t[terraform evaluator] Failed to load module. Maybe try "terraform init"'
    )
    report = asyncio.run(manifests.scan("main.tf", b'module "x" { source = "a/b/c" }'))
    assert "modules" in report.notes[0]


@pytest.mark.parametrize(
    ("state", "message"),
    [
        ({"slow": True}, "longer than"),
        ({"report": None, "code": confine.CANNOT_CONFINE}, "isolate the scanner"),
        ({"report": None, "code": -9}, "more time or memory"),
    ],
)
def test_a_failed_run_says_why_and_leaves_nothing(
    state: dict[str, Any], message: str, scanner: dict[str, Any]
) -> None:
    scanner.update(state)
    with pytest.raises(tools.ToolError, match=message):
        asyncio.run(manifests.scan("a.yaml", b"kind: Pod"))
    assert list(scanner["work"].iterdir()) == []


def test_charts_and_terraform_need_files_isolated(scanner: dict[str, Any]) -> None:
    def files(name: str) -> str:
        asyncio.run(manifests.scan(name, b"x"))
        command = scanner["command"]
        return str(command[command.index("--files") + 1])

    assert files("main.tf") == "required"
    assert files("Chart.yaml") == "required"
    assert files("pod.yaml") == "if-possible"


def test_old_folders_are_removed(scanner: dict[str, Any]) -> None:
    old = scanner["work"] / "check-old"
    old.mkdir(parents=True)
    (old / "a.yaml").write_text("secret")
    os.utime(old, (0, 0))
    asyncio.run(manifests.scan("pod.yaml", b"x"))
    assert not old.exists()


def test_object_names_are_read_from_the_text() -> None:
    objects = manifests._Objects(
        "# a comment\nkind: ConfigMap\nmetadata: {name: conf, namespace: a}\n---\n"
        "metadata:\n  labels:\n    name: wrong\n  name: web\nkind: Deployment\n---\nfoo: bar\n"
    )
    assert objects.at(2) and objects.at(2).ref == "a/ConfigMap/conf"  # type: ignore[union-attr]
    assert objects.at(8) and objects.at(8).kind == "Deployment"  # type: ignore[union-attr]
    assert objects.at(12) is None and objects.at(None) is None
    # Text made to be slow: long lines and many separators.
    manifests._Objects("metadata: " + "{" * 1_000_000)
    manifests._Objects("---\n" * 200_000)


# --- KubeLinter ---------------------------------------------------------------------------------


def _linted(root: str) -> dict[str, Any]:
    def entry(check: str, path: str) -> dict[str, Any]:
        return {
            "Diagnostic": {"Message": f'container "web" fails {check}'},
            "Check": check,
            "Remediation": "Fix it.",
            "Object": {
                "Metadata": {"FilePath": f"{root}/{path}"},
                "K8sObject": {
                    "Namespace": "shop",
                    "Name": "web",
                    "GroupVersionKind": {"Group": "apps", "Version": "v1", "Kind": "Deployment"},
                },
            },
        }

    return {
        "Checks": [],
        "Reports": [entry("privileged-container", "web.yaml"), entry("my-own-check", "web.yaml")],
        "Summary": {"ChecksStatus": "Failed", "KubeLinterVersion": "v0.0.0"},
    }


def test_kubelinter_findings_merge_with_trivys() -> None:
    result, version = kubelinter.parse(_linted("/in"))
    assert version == "v0.0.0"
    assert [(f.title, f.severity) for f in result.findings] == [
        ("Container is privileged", "high"),
        ("My own check", "low"),
    ]
    theirs, _ = manifests.parse_trivy(_recorded(), SOURCE, {"web.yaml"})
    ours = [f for f in theirs.findings if f.title == "Privileged"]
    merged = merge.merge_findings([*ours, *result.findings])
    assert sorted(sorted(c.tool for c in f.checks) for f in merged) == [
        ["kubelinter"],
        ["kubelinter", "trivy"],
    ]
    assert kubelinter.parse({"Reports": None})[0] == ScanResult()
    assert kubelinter.parse({"Reports": [{"Check": "x"}, {}]})[0].findings == []


def test_kubelinter_runs_only_when_an_admin_provides_it(
    scanner: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert tools.kube_linter() is None
    monkeypatch.setattr(get_settings(), "kube_linter_path", "/nowhere/kube-linter")
    report = asyncio.run(manifests.scan("web.yaml", DEPLOYMENT.encode()))
    assert [(t.tool, t.ok) for t in report.tools] == [("trivy", True), ("kubelinter", False)]

    binary = tmp_path / "kube-linter"
    binary.write_text("")
    monkeypatch.setattr(get_settings(), "kube_linter_path", str(binary))
    trivy = runner.run_process

    async def both(command: list[str], *args: Any, **kwargs: Any) -> tuple[int, str]:
        if str(binary) not in command:
            return await trivy(command, *args, **kwargs)
        kwargs["stdout"].write(json.dumps(_linted(command[-1])).encode())
        return 1, "Error: found 2 lint errors"  # that is how it reports findings

    monkeypatch.setattr(runner, "run_process", both)
    report = asyncio.run(manifests.scan("web.yaml", DEPLOYMENT.encode()))
    assert [(t.tool, t.version, t.ok) for t in report.tools][1] == ("kubelinter", "v0.0.0", True)
    assert {f.file for f in report.findings} == {"web.yaml"}


# --- an edit ------------------------------------------------------------------------------------


def test_an_edit_shows_what_it_adds(scanner: dict[str, Any]) -> None:
    def report(source: Path) -> dict[str, Any]:
        def failed(message: str) -> dict[str, Any]:
            return {"ID": "KSV-0017", "Title": "Privileged", "Message": message, "Severity": "HIGH"}

        results = []
        for name in ("before.yaml", "after.yaml"):
            found = [failed("Container 'a' of Deployment 'web'")]
            if "b" in (source / name).read_text():
                found.append(failed("Container 'b' of Deployment 'web'"))
            results.append({"Target": name, "Type": "kubernetes", "Misconfigurations": found})
        return {"Results": results}

    scanner["report"] = report
    result = asyncio.run(manifests.check_edit("a\nb\n", "a\n"))
    assert result.compared
    assert ["'b'" in p.detail for p in result.added] == [True]
    assert ["'a'" in p.detail for p in result.present] == [True]


def test_an_object_the_scanner_does_not_know(scanner: dict[str, Any]) -> None:
    with pytest.raises(manifest_checks.CheckError, match="does not know"):
        asyncio.run(manifests.check_edit("kind: Widget", None))


# --- the API ------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _fresh_counts() -> None:
    security_api._manifest_calls._failures.clear()


def test_checking_needs_a_sign_in_and_no_cluster(
    client: TestClient, scanner: dict[str, Any]
) -> None:
    viewer = _viewer(client, ["shop"])
    anonymous = TestClient(client.app)
    check, upload = "/api/v1/security/manifests/check", "/api/v1/security/manifests/upload"
    assert anonymous.post(check, json={"yaml": "a: b"}).status_code == 401
    assert anonymous.post(f"{upload}?name=a.yaml", content=b"a: b").status_code == 401
    done = viewer.post(check, json={"yaml": "kind: Pod"})
    assert done.status_code == 200 and done.json()["findings"] == []
    assert scanner["seen"] == [{"pasted.yaml": "kind: Pod"}]
    assert viewer.post(f"{upload}?name=a.yaml", content=b"kind: Pod").status_code == 200


def test_uploads_that_are_refused(
    client: TestClient, scanner: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    url = "/api/v1/security/manifests/upload"
    assert client.post(f"{url}?name=a.sh", content=b"x").status_code == 422
    assert client.post(f"{url}?name=a.zip", content=b"PK\x03\x04x").status_code == 422
    large = client.post(f"{url}?name=a.yaml", content=bytes(5 * 1024 * 1024 + 1))
    assert (large.status_code, large.json()["detail"]) == (413, "The most is 5 MB")

    def chunks() -> Any:  # no Content-Length to believe
        for _ in range(8):
            yield bytes(1024 * 1024)

    assert client.post(f"{url}?name=a.yaml", content=chunks()).status_code == 413
    assert scanner["seen"] == []

    class Full:
        def locked(self) -> bool:
            return True

    monkeypatch.setattr(manifests, "_slots", Full())
    assert client.post(f"{url}?name=a.yaml", content=b"x").status_code == 429


def test_many_checks_in_a_row(client: TestClient, scanner: dict[str, Any]) -> None:
    url = "/api/v1/security/manifests/check"
    codes = {client.post(url, json={"yaml": "kind: Pod"}).status_code for _ in range(31)}
    assert codes == {200, 429}


def test_checking_an_edit_follows_edit_access(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[str, str | None]] = []

    async def checker(after: str, before: str | None) -> manifest_checks.ManifestCheck:
        asked.append((after, before))
        return manifest_checks.ManifestCheck(compared=True)

    viewer = _viewer(client, ["shop"])
    edited = DEPLOYMENT.split("---\n")[1]
    monkeypatch.setattr(manifest_checks, "_checker", checker)
    body = {"cluster_id": CLUSTER, "namespace": "shop", "yaml": edited, "before": "x"}
    url = "/api/v1/manager/check"
    assert viewer.post(url, json=body).status_code == 403
    assert client.post(url, json=body).json()["compared"] is True
    assert asked == [(edited, "x")]
    hidden = "apiVersion: v1\nkind: Secret\nmetadata: {name: s}\nstringData: {a: b}\n"
    assert client.post(url, json=body | {"yaml": hidden}).status_code == 422
    assert client.post(url, json=body | {"yaml": "a: ["}).status_code == 422
    assert len(asked) == 1
    monkeypatch.setattr(manifest_checks, "_checker", None)
    assert client.post(url, json=body).status_code == 503


def test_products_share_the_check_without_importing_each_other() -> None:
    manager = Path(manifests.__file__).parents[1] / "manager"
    for path in manager.glob("*.py"):
        assert "products.security" not in path.read_text(), path.name
