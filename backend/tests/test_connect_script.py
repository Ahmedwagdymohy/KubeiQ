"""deploy/connect.sh when kubectl cannot use the cluster: run for real, with stand-ins for kubectl
and curl, in every POSIX shell this machine has."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy/connect.sh"
URL = "http://kubeiq.test:3000"
SHELLS = [s for s in ("sh", "dash", "bash") if shutil.which(s)]

KUBECTL = """#!/bin/sh
echo "$*" >>"$FAKE/calls"
case "$*" in
  "config get-contexts -o name") cat "$FAKE/contexts" ;;
  "config current-context") [ -s "$FAKE/current" ] || exit 1; cat "$FAKE/current" ;;
  *"config view --minify"*) cat "$FAKE/view" ;;
  *version*) cat "$FAKE/down" >&2; exit 1 ;;
  *) exit 1 ;;
esac
"""
# The code check answers 200; the script's own address gives the script.
CURL = """#!/bin/sh
case "$*" in
  *connect.sh) cat "$SCRIPT" ;;
  *connect/check*) printf 200 ;;
  *) exit 1 ;;
esac
"""


class Machine:
    def __init__(self, path: Path, shell: str) -> None:
        self.path, self.shell = path, shell
        for name, text in {"kubectl": KUBECTL, "curl": CURL}.items():
            (path / name).write_text(text)
            (path / name).chmod(0o755)
        self.has(contexts=[], current="")

    def has(self, contexts: list[str], current: str, down: str = "", view: str = "") -> None:
        (self.path / "contexts").write_text("".join(f"{c}\n" for c in contexts))
        (self.path / "current").write_text(current)
        (self.path / "down").write_text(down)
        (self.path / "view").write_text(view)

    def run(self, command: str) -> str:
        """Run a command line; it must fail. Returns what the user reads."""
        env = {
            "PATH": f"{self.path}:{os.environ['PATH']}",
            "FAKE": str(self.path),
            "SCRIPT": str(SCRIPT),
            "KUBEIQ_URL": URL,
        }
        done = subprocess.run(  # noqa: S603 - our own script
            [self.shell, "-c", command], env=env, capture_output=True, text=True, timeout=30
        )
        assert done.returncode == 1, done.stderr
        assert done.stdout == ""
        return done.stderr

    def connect(self, options: str) -> str:
        return self.run(f"{self.shell} {SCRIPT} --code kq_test {options}")

    @property
    def calls(self) -> list[str]:
        return (self.path / "calls").read_text().splitlines()

    def changed_nothing(self) -> bool:
        return not any(w in c for c in self.calls for w in ("apply", "create", "delete"))


@pytest.fixture(params=SHELLS)
def machine(tmp_path: Path, request: pytest.FixtureRequest) -> Machine:
    return Machine(tmp_path, request.param)


def suggested(output: str) -> str:
    return next(line.strip() for line in output.splitlines() if "curl -fsSL" in line)


def test_unknown_context_lists_the_others_and_gives_the_command(machine: Machine) -> None:
    machine.has(contexts=["demo", "gke_prod"], current="demo", down="refused")
    output = machine.connect("--name 'my shop' --context minikube --changes")

    assert "kubectl has no context named minikube" in output
    assert "demo (current)" in output and "gke_prod" in output
    assert "the code in the command still works" in output
    assert suggested(output) == (
        f"curl -fsSL {URL}/api/v1/connect.sh | sh -s -- "
        "--code kq_test --name 'my shop' --changes --context demo"
    )
    assert machine.changed_nothing()
    # It looked for the context and stopped: no other cluster was called.
    assert not any("--context" in call for call in machine.calls)

    # Pasted unchanged, the command gets as far as that cluster.
    assert "The cluster of context demo does not answer" in machine.run(suggested(output))


def test_context_names_are_quoted_and_matched_whole(machine: Machine) -> None:
    machine.has(contexts=["it's $(mine)"], current="", down="refused")
    output = machine.connect("--context mine")
    assert "kubectl has no context named mine" in output
    assert "The cluster of context it's $(mine) does not answer" in machine.run(suggested(output))


def test_no_context_is_selected(machine: Machine) -> None:
    machine.has(contexts=["one", "two"], current="")
    output = machine.connect("")
    assert "No kubectl context is selected" in output
    assert suggested(output).endswith("--context one")
    assert machine.changed_nothing()


def test_kubectl_knows_no_cluster(machine: Machine) -> None:
    output = machine.connect("--context minikube")
    assert "kubectl knows no cluster in this terminal" in output
    assert "kubectl get nodes" in output
    assert "the code in the command still works" in output
    assert machine.changed_nothing()


def test_cluster_that_does_not_answer_says_why(machine: Machine) -> None:
    reason = "The connection to the server 192.168.49.2:8443 was refused"
    machine.has(contexts=["demo"], current="demo", down=f"noise\n{reason}\n")
    output = machine.connect("")
    assert "The cluster of context demo does not answer" in output
    assert reason in output and "noise" not in output
    assert "kubectl --context demo get nodes" in output
    assert machine.changed_nothing()

    machine.has(["demo"], "demo", down=reason, view="provider: minikube.sigs.k8s.io")
    assert "minikube status -p demo" in machine.connect("")


def test_without_a_code_the_kubeconfig_still_goes_to_a_file(machine: Machine) -> None:
    machine.has(contexts=["demo"], current="demo")
    output = machine.run(f"{machine.shell} {SCRIPT} --context other")
    assert suggested(output).endswith("--context demo > kubeiq-cluster.yaml")
    assert "the code" not in output
    removing = machine.run(f"{machine.shell} {SCRIPT} --remove --context other")
    assert suggested(removing).endswith("--remove --context demo")
