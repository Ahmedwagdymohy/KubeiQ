#!/usr/bin/env python3
"""Build the table of verified environments from the records in docs/verified.

    python3 deploy/verify/build.py           # rewrite the table in the page
    python3 deploy/verify/build.py --check   # fail when the page is not what the records say

The page says an environment is verified only when a record of a run says so: the table between
the two markers is written here, from `deploy/verify/record.sh`'s JSON files, and never by hand.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RECORDS = ROOT / "docs" / "verified"
PAGE = ROOT / "docs" / "user" / "verified-environments.md"
START, END = "<!-- verified:start -->", "<!-- verified:end -->"
CHECKS = {
    "connected": "connects and reads",
    "investigation": "investigation",
    "upgrade_advisor": "Upgrade Advisor",
}


def cell(value: object) -> str:
    """Text for a table cell: one line, and nothing that ends the cell or starts markup."""
    text = " ".join(str(value).split())
    return text.replace("|", "/").replace("<", "(").replace(">", ")")[:200]


def load(folder: Path = RECORDS) -> list[dict]:
    records = []
    for path in sorted(folder.glob("*.json")):
        record = json.loads(path.read_text())
        missing = {"name", "date", "kubeiq", "provider", "kubernetes", "checks", "passed"} - set(record)
        if missing:
            raise SystemExit(f"{path.name} lacks {', '.join(sorted(missing))}")
        records.append(record)
    return sorted(records, key=lambda r: (r["date"], r["name"]), reverse=True)


def table(records: list[dict]) -> str:
    if not records:
        return "No environment has a record yet."
    lines = [
        "| Environment | Kubernetes | Connected by | Also running there | What worked | KubeiQ | Date |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in records:
        checks = r["checks"]
        worked = [CHECKS.get(k, k) for k, v in checks.items() if v == "ok"]
        failed = [CHECKS.get(k, k) for k, v in checks.items() if v != "ok"]
        what = ", ".join(worked) or "nothing"
        if failed:
            what += ". **Failed:** " + ", ".join(failed)
        name = cell(r["name"]) + (f" ({cell(r['note'])})" if r.get("note") else "")
        lines.append(
            f"| {name} | {cell(r['provider'])} {cell(r['kubernetes'])}, {int(r.get('nodes', 0))} "
            f"node{'s' if r.get('nodes') != 1 else ''} | {cell(r.get('connection', '?'))} | "
            f"{cell(', '.join(r.get('found') or []) or '-')} | {cell(what)} | {cell(r['kubeiq'])} | "
            f"{cell(r['date'])} |"
        )
    return "\n".join(lines)


def render(page: str, records: list[dict]) -> str:
    before, _, rest = page.partition(START)
    _, _, after = rest.partition(END)
    if not rest or END not in rest:
        raise SystemExit(f"{PAGE.name} lacks the {START} and {END} markers")
    return f"{before}{START}\n{table(records)}\n{END}{after}"


def main() -> int:
    wanted = render(PAGE.read_text(), load())
    if "--check" in sys.argv[1:]:
        if wanted != PAGE.read_text():
            print("The verified environments page is not what the records say. Run build.py")
            return 1
        return 0
    PAGE.write_text(wanted)
    print(f"Wrote {PAGE.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
