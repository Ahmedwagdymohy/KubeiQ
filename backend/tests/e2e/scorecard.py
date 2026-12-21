"""Turns the gate's report into the Scorecard the website shows.

    KUBEIQ_E2E_REPORT=/tmp/report.json uv run pytest tests/e2e
    uv run python tests/e2e/scorecard.py /tmp/report.json --kubernetes v1.37.0

Only what the gate measured goes in: no number here is typed by hand.
"""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
EXPECTED = ROOT / "examples" / "broken-workloads" / "expected.yaml"
OUT = ROOT / "website" / "src" / "data" / "scorecard.json"


def build(report: dict, kubernetes: str | None) -> dict:
    scenarios = []
    for expected in yaml.safe_load(EXPECTED.read_text())["scenarios"]:
        measured = report["scenarios"].get(expected["file"], {})
        scenarios.append(
            {
                "file": expected["file"],
                "failure": expected["type"],
                "workload": expected["workload"],
                "root_cause": measured.get("root_cause", ""),
                "command": measured.get("command", ""),
                "found": bool(measured.get("found")),
                "fixed": measured.get("fixed", False),
            }
        )
    return {
        "generated": datetime.now(UTC).date().isoformat(),
        "kubernetes": kubernetes,
        "settle_seconds": report.get("settle_seconds"),
        "scenarios": scenarios,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--kubernetes", help="server version of the test cluster")
    args = parser.parse_args()
    card = build(json.loads(args.report.read_text()), args.kubernetes)
    OUT.write_text(json.dumps(card, indent=2) + "\n")
    found = sum(s["found"] for s in card["scenarios"])
    print(f"{found} of {len(card['scenarios'])} root causes found; wrote {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
