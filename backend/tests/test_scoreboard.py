"""The scoreboard's own rules (ADR 0041): how answers are graded and which runs count.

The runs themselves need a cluster (``python -m tests.e2e.scoreboard run``); this checks the
parts that decide what the published page says.
"""

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from tests.e2e import scoreboard


def test_there_are_at_least_forty_scenarios_and_each_has_its_manifest() -> None:
    items = scoreboard.scenarios()
    assert len(items) >= 40
    assert len({i["file"] for i in items}) == len(items)
    for item in items:
        folder = scoreboard.GATE if item["set"] == "gate" else scoreboard.EXTRA
        assert (folder / item["file"]).is_file(), item["file"]
        assert item["truth"] and item["accept"] and item["workload"]
        for pattern in item["accept"]:
            re.compile(pattern)


def test_every_extra_manifest_is_listed_and_stays_in_its_own_namespaces() -> None:
    listed = {i["file"] for i in scoreboard.scenarios() if i["set"] == "scoreboard"}
    on_disk = {p.name for p in scoreboard.EXTRA.glob("*.yaml")} - {
        "00-namespaces.yaml",
        "expected.yaml",
    }
    assert listed == on_disk
    for path in scoreboard.EXTRA.glob("*.yaml"):
        if path.name == "expected.yaml":
            continue
        for doc in yaml.safe_load_all(path.read_text()):
            namespace = (doc or {}).get("metadata", {}).get("namespace")
            if doc and doc.get("kind") != "Namespace":
                assert namespace and namespace.startswith("kubeiq-eval"), path.name


def test_a_cause_counts_only_when_every_pattern_matches() -> None:
    accept = ["configmap", "catalog-settings", "does not exist|not found|missing"]
    assert scoreboard.grade("ConfigMap catalog-settings does not exist", accept)
    assert scoreboard.grade("The CONFIGMAP catalog-settings is missing", accept)
    assert not scoreboard.grade("ConfigMap web-settings does not exist", accept)
    assert not scoreboard.grade("Container keeps crashing", accept)
    assert not scoreboard.grade(None, accept)


def diagnosis(root_cause: str, source: str = "rules") -> Any:
    return SimpleNamespace(
        root_cause=root_cause, source=source, confidence=92, agent_steps=[], note=None
    )


def test_a_scenario_without_a_diagnosis_is_missed_not_skipped() -> None:
    items = [
        {
            "file": "a.yaml",
            "set": "scoreboard",
            "workload": ["Deployment/x/a"],
            "truth": "t",
            "accept": ["secret"],
        },
        {
            "file": "b.yaml",
            "set": "scoreboard",
            "workload": ["Deployment/x/b", "Service/x/b"],
            "truth": "t",
            "accept": ["port"],
        },
        {
            "file": "c.yaml",
            "set": "scoreboard",
            "workload": ["Deployment/x/c"],
            "truth": "t",
            "accept": ["quota"],
        },
    ]
    found = {
        "Deployment/x/a": diagnosis("Secret a does not exist"),
        "Service/x/b": diagnosis("Pod is Pending", "ai"),
    }
    a, b, c = scoreboard._score(items, found)
    assert a["found"] and a["source"] == "rules"
    assert not b["found"] and b["source"] == "ai" and b["root_cause"] == "Pod is Pending"
    assert not c["found"] and "source" not in c
    # The Jobs of a CronJob carry a generated suffix.
    job = [items[2] | {"workload": ["CronJob/x/c", "Job/x/c-*"]}]
    assert scoreboard._score(job, {"Job/x/c-2997": diagnosis("quota is used up")})[0]["found"]
    assert not scoreboard._score(job, {"Job/x/cc-1": diagnosis("quota is used up")})[0]["found"]


def column(name: str, valid: bool | None, found: int = 1) -> dict[str, Any]:
    """A run that found every gate scenario and ``found`` of the open set."""
    listed = scoreboard.scenarios()
    left = found
    scored = []
    for item in listed:
        hit = item["set"] == "gate" or left > 0
        left -= item["set"] != "gate" and hit
        scored.append(
            {"file": item["file"], "set": item["set"], "found": hit, "source": "rules",
             "root_cause": "x | y"}
        )  # fmt: skip
    out: dict[str, Any] = {
        "column": name,
        "model": None if name == scoreboard.RULES else name,
        "local_model": False,
        "kubeiq": "0.6.0",
        "kubernetes": "v1.37.0",
        "date": "2026-12-31",
        "settle_seconds": 200,
        "summary": {
            "answered_by_rules": 50, "answered_by_model": 0, "no_diagnosis": 0,
            "scan_seconds": 9.5, "model_calls": 0,
            "tokens": 0, "cost_usd": 0.0, "tool_calls": 0,
        },
        "scenarios": scored,
    }  # fmt: skip
    if valid is not None:
        out |= {"valid": valid, "canary_seconds": 8.0 if valid else 212.0}
    return out


@pytest.fixture
def board(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(scoreboard, "OUT", tmp_path)
    monkeypatch.setattr(scoreboard, "RESULTS", tmp_path / "results")
    (tmp_path / "results").mkdir()
    return tmp_path


def write(board: Path, *columns: dict[str, Any]) -> tuple[dict[str, Any], str]:
    for c in columns:
        (board / "results" / f"{scoreboard._slug(c['column'])}.json").write_text(json.dumps(c))
    scoreboard.build(SimpleNamespace())
    return json.loads((board / "scoreboard.json").read_text()), (board / "README.md").read_text()


def test_a_run_on_a_cluster_too_busy_to_behave_is_left_out_of_the_table(board: Path) -> None:
    data, page = write(
        board, column("rules", True, 28), column("ollama/slow", False, 3), column("old", None, 35)
    )
    assert [c["column"] for c in data["columns"]] == ["rules"]
    assert {c["column"] for c in data["not_counted"]} == {"ollama/slow", "old"}
    # The open set is the score; the gate, which the rules cannot miss, is counted apart.
    assert "| **28 of 38** (74%) | 18 of 18 |" in page
    assert data["columns"][0]["sets"] == {
        "gate": {"scenarios": 18, "found": 18, "found_by_model": 0},
        "scoreboard": {"scenarios": 38, "found": 28, "found_by_model": 0},
    }
    assert "of 56" not in page  # the two are never added up
    assert "3 of 38" not in page and "35 of 38" not in page
    assert "took 212.0 s to run a pod that only exits" in page
    assert "No model has been run yet" in page
    assert "| Open set | " in page and "| Release gate | " in page  # each row says its set
    assert page.count("**Missed**: x \\| y") == 10  # a miss shows the line; a find does not


def test_with_no_counted_run_the_page_shows_no_number(board: Path) -> None:
    data, page = write(board, column("rules", False, 31))
    assert data["columns"] == []
    assert "No run counts yet" in page
    assert "31 of 38" not in page and "| | Open set |" not in page


def test_models_are_listed_after_the_rules_and_marked_local(board: Path) -> None:
    local = column("ollama/qwen", True, 52) | {"local_model": True}
    data, page = write(board, local, column("rules", True, 49))
    assert [c["column"] for c in data["columns"]] == ["rules", "ollama/qwen"]
    assert "Rules + `ollama/qwen` (local)" in page
    assert "No model has been run yet" not in page


def test_a_sentence_that_fits_any_failure_does_not_pass() -> None:
    """Review M15: three scenarios passed on what the rules say about every missing file and
    every refused write. Their patterns now ask for the thing itself."""
    accept = {i["file"]: i["accept"] for i in scoreboard.scenarios()}
    generic = "Expected file is missing in the container"
    assert not scoreboard.grade(generic, accept["missing-file.yaml"])
    assert not scoreboard.grade(generic, accept["nginx-missing-config.yaml"])
    assert not scoreboard.grade(
        "Permission denied on a file or directory", accept["read-only-filesystem.yaml"]
    )
    assert scoreboard.grade(
        "The app reads /etc/geo/regions.yaml, which does not exist", accept["missing-file.yaml"]
    )
    assert scoreboard.grade(
        "nginx cannot start: /etc/nginx/site.conf not found", accept["nginx-missing-config.yaml"]
    )
    assert scoreboard.grade(
        "The root filesystem is read-only, so writing /var/cache fails",
        accept["read-only-filesystem.yaml"],
    )
    # No open-set scenario is graded by one pattern that only names a kind of thing.
    for item in scoreboard.scenarios():
        if item["set"] == "scoreboard":
            assert item["accept"] != ["file"] and "|file" not in item["accept"][0], item["file"]


def test_only_a_cluster_that_is_named_as_a_local_one_is_taken() -> None:
    assert scoreboard.local_problem("127.0.0.1", "kind-kubeiq-scoreboard") is None
    assert scoreboard.local_problem("localhost", "minikube") is None
    assert scoreboard.local_problem("127.0.0.1", "k3d-dev") is None
    # A real cluster reached through a tunnel is on 127.0.0.1 too.
    tunnelled = scoreboard.local_problem("127.0.0.1", "gke_acme_europe-west1_production")
    assert tunnelled and "Refusing to run on the context" in tunnelled
    assert scoreboard.local_problem("127.0.0.1", "")
    remote = scoreboard.local_problem("34.118.12.9", "kind-looks-local")
    assert remote and "Refusing to run against 34.118.12.9" in remote


def test_no_published_number_adds_the_two_sets_up() -> None:
    """The gate's patterns are the rules' own sentences. A total would hide that."""
    published = scoreboard.OUT
    files = [published / "scoreboard.json", *sorted((published / "results").glob("*.json"))]
    assert len(files) > 1
    for file in files:
        data = json.loads(file.read_text())
        for run in data.get("columns", []) + data.get("not_counted", []) or [data]:
            assert not {"found", "scenarios", "found_by_model"} & set(run["summary"]), file.name
            assert set(run["sets"]) == set(scoreboard.SETS)
