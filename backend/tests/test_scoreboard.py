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
    first = scoreboard.scenarios()[0]
    out: dict[str, Any] = {
        "column": name,
        "model": None if name == scoreboard.RULES else name,
        "local_model": False,
        "kubeiq": "0.6.0",
        "kubernetes": "v1.37.0",
        "date": "2026-12-31",
        "settle_seconds": 200,
        "summary": {
            "scenarios": 56, "found": found, "answered_by_rules": 50, "answered_by_model": 0,
            "found_by_model": 0, "no_diagnosis": 0, "scan_seconds": 9.5, "model_calls": 0,
            "tokens": 0, "cost_usd": 0.0, "tool_calls": 0,
        },
        "scenarios": [
            {"file": first["file"], "set": "gate", "found": True, "source": "rules",
             "root_cause": "x | y"}
        ],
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
        board, column("rules", True, 49), column("ollama/slow", False, 3), column("old", None, 55)
    )
    assert [c["column"] for c in data["columns"]] == ["rules"]
    assert {c["column"] for c in data["not_counted"]} == {"ollama/slow", "old"}
    assert "**49 of 56** (88%)" in page
    assert "3 of 56" not in page and "55 of 56" not in page
    assert "took 212.0 s to run a pod that only exits" in page
    assert "No model has been run yet" in page
    assert "x \\| y" not in page  # found: the line is shown only for misses


def test_with_no_counted_run_the_page_shows_no_number(board: Path) -> None:
    data, page = write(board, column("rules", False, 31))
    assert data["columns"] == []
    assert "No run counts yet" in page
    assert "31 of 56" not in page and "| Root causes found |" not in page


def test_models_are_listed_after_the_rules_and_marked_local(board: Path) -> None:
    local = column("ollama/qwen", True, 52) | {"local_model": True}
    data, page = write(board, local, column("rules", True, 49))
    assert [c["column"] for c in data["columns"]] == ["rules", "ollama/qwen"]
    assert "Rules + `ollama/qwen` (local)" in page
    assert "No model has been run yet" not in page
