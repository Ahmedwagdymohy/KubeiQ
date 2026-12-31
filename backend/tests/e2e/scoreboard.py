"""The public scoreboard: how many root causes KubeiQ finds, with the rules alone and with a model.

Run from ``backend/``, against a throwaway local cluster (kind, minikube, k3d) only:

    # 1. Break the cluster and score the rules. No model, no key, no cost.
    uv run python -m tests.e2e.scoreboard run --kubeconfig /tmp/kq.kubeconfig --apply

    # 2. One more column per model, on the same cluster. A local one needs no key:
    uv run python -m tests.e2e.scoreboard run --kubeconfig /tmp/kq.kubeconfig \\
        --model ollama/qwen2.5-coder:14b --api-base http://localhost:11434
    KUBEIQ_LLM_API_KEY=... uv run python -m tests.e2e.scoreboard run \\
        --kubeconfig /tmp/kq.kubeconfig --model openai/gpt-4.1

    # 3. Turn the results into docs/scoreboard/scoreboard.json and docs/scoreboard/README.md.
    uv run python -m tests.e2e.scoreboard build

Every number comes from a run: nothing in the results is typed by hand, and a column exists only
when its run was made. A scenario counts as found when the one-line root cause KubeiQ shows for
that workload matches every pattern in the scenario's ``accept`` list. The patterns are written
from what is broken, before looking at any answer, and are the same for the rules and for every
model. No model grades another model.
"""

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

ROOT = Path(__file__).resolve().parents[3]
GATE = ROOT / "examples" / "broken-workloads"
EXTRA = ROOT / "examples" / "scoreboard"
OUT = ROOT / "docs" / "scoreboard"
RESULTS = OUT / "results"
LOCAL_HOSTS = {
    "127.0.0.1",
    "localhost",
    "::1",
    "host.docker.internal",
    "kubernetes.docker.internal",
}
# Names a throwaway cluster on this machine gives its kubeconfig context. The address alone
# proves little: a tunnel to a real cluster is on 127.0.0.1 too.
LOCAL_CONTEXTS = ("kind-", "k3d-", "minikube", "docker-desktop", "rancher-desktop", "colima")
RULES = "rules"
SETS = {"gate": "Release gate", "scoreboard": "Open set"}


def local_problem(host: str, context: str) -> str | None:
    """Why this is not a cluster to break workloads on, or None when it is one."""
    if host not in LOCAL_HOSTS:
        return f"Refusing to run against {host}: the scenarios break workloads. Use kind"
    if not context.startswith(LOCAL_CONTEXTS):
        return (
            f"Refusing to run on the context {context or '(none)'}: the scenarios break "
            "workloads, and only a kind, k3d, minikube or desktop cluster is taken as local"
        )
    return None


def by_set(scored: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Found and total for the release gate and for the open set, which mean different things:
    the gate's patterns are the rule engine's own sentences, so the rules cannot miss there."""
    return {
        name: {
            "scenarios": sum(s["set"] == name for s in scored),
            "found": sum(s["found"] for s in scored if s["set"] == name),
            "found_by_model": sum(
                s["found"] for s in scored if s["set"] == name and s.get("source") == "ai"
            ),
        }
        for name in SETS
    }


def scenarios() -> list[dict[str, Any]]:
    """The release gate's 18 workloads and the scoreboard's own, in one list."""
    found: list[dict[str, Any]] = []
    gate = yaml.safe_load((GATE / "expected.yaml").read_text())
    for s in gate["scenarios"]:
        found.append(
            {
                "file": s["file"],
                "set": "gate",
                "path": GATE / s["file"],
                "workload": [s["workload"]],
                "namespace": gate["namespace"],
                "truth": s.get("truth") or s["type"],
                "accept": [s["root_cause"]],
            }
        )
    for s in yaml.safe_load((EXTRA / "expected.yaml").read_text())["scenarios"]:
        workloads = s["workload"] if isinstance(s["workload"], list) else [s["workload"]]
        found.append(
            {
                "file": s["file"],
                "set": "scoreboard",
                "path": EXTRA / s["file"],
                "workload": workloads,
                "namespace": workloads[0].split("/")[1],
                "truth": s["truth"],
                "accept": s["accept"],
            }
        )
    return found


def grade(root_cause: str | None, accept: list[str]) -> bool:
    return bool(root_cause) and all(
        re.search(pattern, root_cause or "", re.IGNORECASE) for pattern in accept
    )


def _kubectl(kubeconfig: str, *args: str, check: bool = True) -> str:
    done = subprocess.run(  # noqa: S603 - fixed arguments, a test cluster
        ["kubectl", "--kubeconfig", kubeconfig, *args],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    if check and done.returncode != 0:
        sys.exit(f"kubectl {' '.join(args)} failed:\n{done.stderr.strip()}")
    return done.stdout


def apply(kubeconfig: str, items: list[dict[str, Any]]) -> None:
    _kubectl(kubeconfig, "apply", "-f", str(GATE / "00-namespace.yaml"))
    _kubectl(kubeconfig, "apply", "-f", str(EXTRA / "00-namespaces.yaml"))
    for item in items:
        _kubectl(kubeconfig, "apply", "-f", str(item["path"]))


async def _scan(
    api: Any, namespaces: list[str], llm: Any, steps: int
) -> tuple[dict[str, Any], float]:
    """Every diagnosis by incident id, and how long the scans took."""
    from kubeiq.agent.service import diagnose
    from kubeiq.collectors.models import Scope
    from kubeiq.core.config import Settings

    settings = Settings(llm_model=None, agent_max_incidents=1000, agent_max_steps=steps)
    started = time.monotonic()
    found: dict[str, Any] = {}
    for namespace in namespaces:
        scope = Scope(cluster_id="scoreboard", namespace=namespace)
        report = await diagnose(api, scope, settings, llm)
        found.update({d.incident_id: d for d in report.diagnoses})
    return found, time.monotonic() - started


def _is(ref: str, want: str) -> bool:
    """``want`` is an incident's workload; a trailing * stands for a generated suffix."""
    return ref.startswith(want[:-1]) if want.endswith("*") else ref == want


def _score(items: list[dict[str, Any]], found: dict[str, Any]) -> list[dict[str, Any]]:
    scored = []
    for item in items:
        diagnosis = next(
            (found[ref] for want in item["workload"] for ref in sorted(found) if _is(ref, want)),
            None,
        )
        entry: dict[str, Any] = {
            "file": item["file"],
            "set": item["set"],
            "workload": item["workload"][0],
            "truth": item["truth"],
            "found": False,
        }
        if diagnosis is not None:
            entry.update(
                found=grade(diagnosis.root_cause, item["accept"]),
                source=diagnosis.source,
                root_cause=diagnosis.root_cause,
                confidence=diagnosis.confidence,
                tool_calls=len(diagnosis.agent_steps),
            )
            if diagnosis.note and diagnosis.source == "rules" and "failed" in diagnosis.note:
                entry["note"] = diagnosis.note
        scored.append(entry)
    return scored


CANARY_LIMIT = 60  # seconds for a pod that only exits; a healthy kind node needs about ten
CANARY_WAIT = 240


CANARY_KEPT = 120  # seconds after which the cluster removes a finished canary by itself


def _canary(api: Any, namespace: str) -> float:
    """How long the cluster takes to run a pod that does nothing. On a starved node the kubelet
    restarts crashed containers minutes late and failures stop looking like themselves, so a run
    made then measures the machine, not KubeiQ. ``build`` leaves such a run out of the table.

    The pod is a Job's, with a time to live, so the cluster clears it away and nothing is left."""
    from kubernetes.client import BatchV1Api

    batch = BatchV1Api(api)
    name = f"scoreboard-canary-{int(time.time())}"
    labels = {"kubeiq.io/scoreboard": "canary"}
    body = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name, "labels": labels},
        "spec": {
            "ttlSecondsAfterFinished": CANARY_KEPT,
            "backoffLimit": 0,
            "activeDeadlineSeconds": 600,
            "template": {
                "metadata": {"labels": labels},
                "spec": {
                    "restartPolicy": "Never",
                    "containers": [
                        {"name": "canary", "image": "busybox:1.36", "command": ["true"]}
                    ],
                },
            },
        },
    }
    began = time.monotonic()
    batch.create_namespaced_job(namespace, body, _request_timeout=60)
    while time.monotonic() - began < CANARY_WAIT:
        status = batch.read_namespaced_job_status(name, namespace, _request_timeout=60).status
        if status and (status.succeeded or status.failed):
            break
        time.sleep(2)
    return round(time.monotonic() - began, 1)


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9.]+", "-", name.lower()).strip("-")


async def run(args: argparse.Namespace) -> None:
    # A scratch database for what a model call records; set before anything of KubeiQ loads.
    scratch = tempfile.mkdtemp(prefix="kubeiq-scoreboard-")
    os.environ["KUBEIQ_DATABASE_URL"] = f"sqlite+aiosqlite:///{scratch}/scoreboard.db"
    os.environ["KUBEIQ_DATA_DIR"] = scratch
    os.environ.setdefault("KUBEIQ_MASTER_KEY", "scoreboard-run-only")

    from kubernetes import config as k8s_config
    from kubernetes.client import ApiClient, Configuration, VersionApi
    from pydantic import SecretStr

    from kubeiq import __version__
    from kubeiq.agent.connection import Connection, Task
    from kubeiq.agent.llm import LiteLLMClient
    from kubeiq.core.config import Settings
    from kubeiq.db.migrate import upgrade_database

    configuration = Configuration()
    k8s_config.load_kube_config(config_file=args.kubeconfig, client_configuration=configuration)
    host = urlsplit(configuration.host).hostname or ""
    _, active = k8s_config.list_kube_config_contexts(config_file=args.kubeconfig)
    if problem := local_problem(host, str((active or {}).get("name") or "")):
        sys.exit(problem)
    api = ApiClient(configuration)
    kubernetes = VersionApi(api).get_code().git_version

    items = scenarios()
    if args.only:
        items = [i for i in items if any(part in i["file"] for part in args.only)]
    namespaces = list(dict.fromkeys(i["namespace"] for i in items))
    if args.apply:
        apply(args.kubeconfig, items)

    llm = None
    column = RULES
    if args.model:
        await upgrade_database()
        key = os.environ.get(args.api_key_env)
        connection = Connection(
            id="scoreboard",
            name="scoreboard",
            model=args.model,
            api_base=args.api_base,
            api_key=SecretStr(key) if key else None,
            saved=False,
        )
        settings = Settings(llm_model=args.model, llm_timeout=args.timeout)
        llm = LiteLLMClient(settings, connection, Task.INVESTIGATION)
        column = args.label or args.model

    # The failures need time to show: a crash loop a few restarts, a CronJob its first run.
    settled = 0.0
    if args.settle:
        began, last, same = time.monotonic(), "", 0
        while True:
            found, _ = await _scan(api, namespaces, None, args.steps)
            now = json.dumps([(s["file"], s["found"]) for s in _score(items, found)])
            same = same + 1 if now == last else 0
            last = now
            settled = time.monotonic() - began
            if (settled >= args.settle_min and same >= 2) or settled >= args.settle:
                break
            await asyncio.sleep(15)

    canary_namespace = "default"
    before = await asyncio.to_thread(_canary, api, canary_namespace)
    found, seconds = await _scan(api, namespaces, llm, args.steps)
    canary = max(before, await asyncio.to_thread(_canary, api, canary_namespace))
    scored = _score(items, found)
    by_model = [s for s in scored if s.get("source") == "ai"]
    usage = getattr(llm, "usage", None)
    result = {
        "column": column,
        "model": args.model,
        "local_model": bool(args.model and args.local),
        "kubeiq": __version__,
        "kubernetes": kubernetes,
        "date": datetime.now(UTC).date().isoformat(),
        "settle_seconds": round(settled),
        # Whether the cluster was fit to measure on (see _canary).
        "canary_seconds": canary,
        "valid": canary <= CANARY_LIMIT,
        "sets": by_set(scored),
        # How the run went. No "found" here: the two sets mean different things and are never
        # added up (``sets`` has each).
        "summary": {
            "answered_by_rules": sum(s.get("source") == "rules" for s in scored),
            "answered_by_model": len(by_model),
            "no_diagnosis": sum("source" not in s for s in scored),
            "scan_seconds": round(seconds, 1),
            "model_calls": usage.calls if usage else 0,
            "tokens": usage.tokens if usage else 0,
            "cost_usd": usage.cost if usage else 0.0,
            "tool_calls": sum(s.get("tool_calls", 0) for s in scored),
        },
        "scenarios": scored,
    }
    if args.only:
        print(json.dumps(result, indent=1))
        return
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"{_slug(column)}.json"
    path.write_text(json.dumps(result, indent=2) + "\n")
    said = ", ".join(
        f"{SETS[name].lower()} {n['found']} of {n['scenarios']}"
        for name, n in result["sets"].items()
    )
    print(f"{column}: {said}; wrote {path}")
    if not result["valid"]:
        print(
            f"NOT COUNTED: the cluster took {canary} s to run a pod that only exits "
            f"(limit {CANARY_LIMIT} s). The machine is too busy; run again when it is quiet"
        )


def _percent(found: int, total: int) -> str:
    return f"{round(100 * found / total)}%" if total else "-"


def build(_: argparse.Namespace) -> None:
    columns = [json.loads(p.read_text()) for p in sorted(RESULTS.glob("*.json"))]
    if not columns:
        sys.exit(f"No results in {RESULTS}. Run the scoreboard first")
    # A run made on a cluster too busy to behave is kept as a file and left out of the table.
    left_out = [c for c in columns if not c.get("valid", False)]
    columns = [c for c in columns if c.get("valid", False)]
    columns.sort(key=lambda c: (c["column"] != RULES, c["column"]))
    listed = scenarios()
    rows = []
    for item in listed:
        row: dict[str, Any] = {"file": item["file"], "set": item["set"], "truth": item["truth"]}
        row["results"] = {}
        for column in columns:
            entry = next((s for s in column["scenarios"] if s["file"] == item["file"]), None)
            if entry is not None:
                row["results"][column["column"]] = {
                    key: entry[key]
                    for key in ("found", "source", "root_cause", "confidence", "tool_calls")
                    if key in entry
                }
        rows.append(row)
    board = {
        "generated": datetime.now(UTC).date().isoformat(),
        "columns": [
            {key: c[key] for key in c if key != "scenarios"}
            | {"complete": len(c["scenarios"]) == len(listed), "sets": by_set(c["scenarios"])}
            for c in columns
        ],
        "not_counted": [
            {"column": c["column"], "date": c["date"], "canary_seconds": c.get("canary_seconds")}
            for c in left_out
        ],
        "scenarios": rows,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "scoreboard.json").write_text(json.dumps(board, indent=2) + "\n")
    (OUT / "README.md").write_text(_page(board))
    print(f"wrote {OUT / 'scoreboard.json'} and {OUT / 'README.md'}")


def _page(board: dict[str, Any]) -> str:
    columns = board["columns"]
    rules = next((c for c in columns if c["column"] == RULES), None)
    lines = [
        "# KubeiQ Scoreboard",
        "",
        "<!-- Generated by `uv run python -m tests.e2e.scoreboard build`. Do not edit by hand. -->",
        "",
        "How many root causes KubeiQ finds in intentionally broken workloads on a real cluster:",
        "with its rules alone, and with a model on top. Every number below comes from a run.",
        "Nothing is typed in, and a model has a column only when its run was made.",
        "",
        "There are two sets, and they are counted apart:",
        "",
        "- **Open set**: scenarios written for this page. Their patterns were written from what",
        "  is broken and ask for the thing itself. This is the number that can go down.",
        "- **Release gate**: the workloads every release must pass. Their patterns are the rule",
        "  engine's own sentences, so the rules find all of them by construction. It shows that",
        "  nothing regressed, and says nothing about how good the rules are.",
        "",
        "| | Open set | Release gate | Answered by rules | Answered by the model | Model cost | "
        "Tokens | Tool calls | Scan time | KubeiQ | Kubernetes | Date |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for c in columns:
        s = c["summary"]
        name = "**Rules only, no model**" if c["column"] == RULES else f"Rules + `{c['column']}`"
        if c.get("local_model"):
            name += " (local)"
        cost = "-" if c["column"] == RULES else "not known"
        if c["column"] != RULES and s["cost_usd"] is not None:
            cost = f"${s['cost_usd']:.2f}"
        open_set, gate = c["sets"]["scoreboard"], c["sets"]["gate"]
        lines.append(
            f"| {name} | **{open_set['found']} of {open_set['scenarios']}**"
            f" ({_percent(open_set['found'], open_set['scenarios'])})"
            f" | {gate['found']} of {gate['scenarios']}"
            f" | {s['answered_by_rules']} | {s['answered_by_model']} | {cost}"
            f" | {s['tokens'] or '-'}"
            f" | {s['tool_calls'] or '-'} | {s['scan_seconds']} s | {c['kubeiq']}"
            f" | {c['kubernetes']} | {c['date']} |"
        )
    if not columns:
        lines[-2:] = [
            "**No run counts yet.** A run is counted only when the test cluster was fit to measure",
            "on. See [Reproduce It](#reproduce-it) to make one.",
        ]
    if board.get("not_counted"):
        lines += ["", "Runs left out, because the cluster was too busy to behave normally:", ""]
        lines += [
            f"- `{c['column']}` on {c['date']}: the cluster took {c['canary_seconds']} s to run a"
            f" pod that only exits (the limit is {CANARY_LIMIT} s)"
            if c.get("canary_seconds") is not None
            else f"- `{c['column']}` on {c['date']}: made before the cluster check existed"
            for c in board["not_counted"]
        ]
    if len(columns) == 1 and rules is not None:
        lines += [
            "",
            "**No model has been run yet.** The table has one row because one run was made. To add",
            "a row for a model, local ones included, see [Reproduce It](#reproduce-it).",
        ]
    lines += [
        "",
        "## How It Is Scored",
        "",
        "- Each scenario is a workload that is broken in one known way, applied to a kind cluster.",
        "  The open-set scenarios each have a namespace of their own and are scanned one at a",
        "  time, as a single incident would be.",
        "- KubeiQ scans the namespace. The one-line root cause it shows for that workload must",
        "  match every pattern of the scenario. The patterns are the same for the rules and for",
        "  every model.",
        "- Open set: the patterns are in `examples/scoreboard/expected.yaml`. They were written",
        "  from what is broken, and each asks for the thing itself: the file's name, the host,",
        "  the port. A sentence that fits any failure does not pass.",
        "- Release gate: the pattern is the exact sentence the rule engine gives for that",
        "  workload (`examples/broken-workloads/expected.yaml`). For those the fix command is",
        "  also run and the workload must recover (`backend/tests/e2e/test_examples.py`).",
        "- No model grades a model. A cause that is right but worded outside the patterns counts",
        "  as missed; the table below shows the exact line, so you can judge it yourself.",
        '- "Answered by rules" needed no model call and cost nothing.',
        "- Before and after the scan the runner times a pod that only exits. On a machine too",
        f"  busy to run it within {CANARY_LIMIT} seconds, crashed containers restart minutes late",
        "  and failures stop looking like themselves, so that run is kept out of the table.",
        "",
        "## Every Scenario",
        "",
        "| Scenario | Set | What is broken | " + " | ".join(c["column"] for c in columns) + " |",
        "|---|---|---|" + "---|" * len(columns),
    ]
    for row in board["scenarios"]:
        cells = []
        for c in columns:
            r = row["results"].get(c["column"])
            if r is None:
                cells.append("not run")
            elif "root_cause" not in r:
                cells.append("**Missed**: no diagnosis")
            else:
                by = "" if r.get("source") == "rules" else " (model)"
                said = r["root_cause"].replace("|", "\\|")
                cells.append(f"Found{by}" if r["found"] else f"**Missed**{by}: {said}")
        lines.append(
            f"| `{row['file'].removesuffix('.yaml')}` | {SETS[row['set']]} | {row['truth']} | "
            + " | ".join(cells)
            + " |"
        )
    lines += [
        "",
        "## Reproduce It",
        "",
        "You need Docker, kind, kubectl and uv. It takes about ten minutes for the rules.",
        "",
        "```bash",
        "export KQ=/tmp/kq-scoreboard.kubeconfig",
        "kind create cluster --name kubeiq-scoreboard --kubeconfig $KQ",
        "cd backend && uv sync",
        "uv run python -m tests.e2e.scoreboard run --kubeconfig $KQ --apply",
        "",
        "# A column for a local model (Ollama here), on the same cluster:",
        "uv run python -m tests.e2e.scoreboard run --kubeconfig $KQ \\",
        "  --model ollama/qwen2.5-coder:14b --api-base http://localhost:11434 --local",
        "",
        "# A column for a hosted model. The key is read from the environment, never written down:",
        "KUBEIQ_LLM_API_KEY=... uv run python -m tests.e2e.scoreboard run \\",
        "  --kubeconfig $KQ --model openai/gpt-4.1",
        "",
        "uv run python -m tests.e2e.scoreboard build   # this page and scoreboard.json",
        "kind delete cluster --name kubeiq-scoreboard",
        "```",
        "",
        "The runner refuses any cluster that is not local: the scenarios break workloads. It",
        "takes a cluster as local when its address is this machine and its context is named as",
        "kind, k3d, minikube or a desktop cluster names theirs.",
        "",
        "## What This Does Not Show",
        "",
        "- These are single, injected faults on a small cluster. Real incidents overlap and are",
        "  noisier. A high score here is a floor for the common cases, not a promise.",
        "- Several scenarios print their error line from a shell script. That tests whether the",
        "  line is read correctly, not whether a real database would print the same one.",
        "- Failures that need metrics over time (CPU throttling, slow memory growth) are not in",
        "  the set: a kind cluster has no metrics history.",
        "- The public ITBench tasks are not run yet.",
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    r = commands.add_parser("run", help="scan the cluster and write one column of results")
    r.add_argument("--kubeconfig", required=True, help="a local test cluster's kubeconfig")
    r.add_argument("--apply", action="store_true", help="apply the scenarios first")
    r.add_argument("--model", help="LiteLLM model name; without it only the rules run")
    r.add_argument("--api-base", help="the model's endpoint (Ollama, vLLM, a proxy)")
    r.add_argument("--api-key-env", default="KUBEIQ_LLM_API_KEY", help="variable holding the key")
    r.add_argument("--label", help="the column's name (default: the model's name)")
    r.add_argument("--local", action="store_true", help="mark the model as running locally")
    r.add_argument("--steps", type=int, default=6, help="tool-call rounds per investigation")
    r.add_argument("--timeout", type=float, default=120.0, help="seconds per model call")
    r.add_argument("--settle", type=int, default=420, help="longest wait for failures to show")
    r.add_argument("--settle-min", type=int, default=150, help="shortest wait")
    r.add_argument("--only", nargs="*", help="only scenarios whose file name contains this")
    commands.add_parser("build", help="merge the results into scoreboard.json and README.md")
    args = parser.parse_args()
    if args.command == "run":
        asyncio.run(run(args))
    else:
        build(args)


if __name__ == "__main__":
    main()
