"""An evidence pack: one framework, one period, as a ZIP an auditor can keep.

summary.md            what is in the pack, requirement by requirement, disclaimer first
evidence.json         the same, for tools
mapping.csv           requirement -> evidence -> where to see it in KubeiQ
<source>.csv          the rows behind each block of evidence
MANIFEST.sha256       the digest of every other file, so a changed pack shows
"""

import csv
import hashlib
import io
import json
import zipfile
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel

from kubeiq_ee.evidence.collect import Evidence
from kubeiq_ee.evidence.mapping import (
    DISCLAIMER,
    FRAMEWORKS,
    Framework,
    Requirement,
    Source,
    for_framework,
)

Coverage = Literal["evidence", "partial", "none"]
_SAYS: dict[Coverage, str] = {
    "evidence": "Evidence available",
    "partial": "Some evidence available",
    "none": "No evidence yet",
}


class Mapped(BaseModel):
    requirement: Requirement
    coverage: Coverage
    evidence: list[Evidence]


class Pack(BaseModel):
    framework: Framework
    name: str
    disclaimer: str = DISCLAIMER
    generated_at: datetime
    generated_by: str
    period_from: datetime
    period_to: datetime
    kubeiq_version: str
    requirements: list[Mapped]


def coverage(blocks: list[Evidence]) -> Coverage:
    found = sum(1 for b in blocks if b.found)
    return "evidence" if found == len(blocks) else "partial" if found else "none"


def build(
    framework: Framework,
    blocks: dict[Source, Evidence],
    *,
    since: datetime,
    until: datetime,
    by: str,
    version: str,
) -> Pack:
    mapped = []
    for requirement in for_framework(framework):
        mine = [blocks[s] for s in requirement.sources]
        mapped.append(Mapped(requirement=requirement, coverage=coverage(mine), evidence=mine))
    return Pack(
        framework=framework,
        name=FRAMEWORKS[framework],
        generated_at=until,
        generated_by=by,
        period_from=since,
        period_to=until,
        kubeiq_version=version,
        requirements=mapped,
    )


def _cell(value: Any) -> str:
    """A CSV cell that a spreadsheet will not run as a formula."""
    if value is None:
        return ""
    text = value.isoformat() if isinstance(value, datetime) else str(value)
    return f"'{text}" if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _csv(rows: list[dict[str, Any]]) -> str:
    out = io.StringIO()
    if rows:
        writer = csv.writer(out)
        columns = list(rows[0])
        writer.writerow(columns)
        for row in rows:
            writer.writerow([_cell(row.get(c)) for c in columns])
    return out.getvalue()


def summary(pack: Pack) -> str:
    day = "%Y-%m-%d"
    lines = [
        f"# Evidence pack: {pack.name}",
        "",
        f"> {pack.disclaimer}",
        "",
        f"- Period: {pack.period_from.strftime(day)} to {pack.period_to.strftime(day)}",
        f"- Generated: {pack.generated_at.strftime('%Y-%m-%d %H:%M UTC')} by {pack.generated_by}",
        f"- KubeiQ {pack.kubeiq_version}",
        "",
    ]
    for item in pack.requirements:
        r = item.requirement
        lines += [f"## {r.article}: {r.title}", "", f"**{_SAYS[item.coverage]}**", ""]
        for block in item.evidence:
            state = block.summary if block.found else f"{block.summary} (nothing recorded)"
            lines += [
                f"- **{block.title}.** {state}. See `{block.source}.csv`.",
                f"  - {block.how}",
            ]
        if r.note:
            lines += ["", f"Not covered: {r.note}"]
        lines.append("")
    return "\n".join(lines)


def archive(pack: Pack) -> bytes:
    files: dict[str, str] = {
        "summary.md": summary(pack),
        "evidence.json": json.dumps(pack.model_dump(mode="json"), indent=2),
    }
    mapping = [
        {
            "article": item.requirement.article,
            "requirement": item.requirement.title,
            "coverage": _SAYS[item.coverage],
            "evidence": block.title,
            "file": f"{block.source}.csv",
            "where_in_kubeiq": block.how,
            "not_covered": item.requirement.note,
        }
        for item in pack.requirements
        for block in item.evidence
    ]
    files["mapping.csv"] = _csv(mapping)
    for item in pack.requirements:
        for block in item.evidence:
            rows = block.rows or [{"fact": k, "value": v} for k, v in block.facts.items()]
            files.setdefault(f"{block.source}.csv", _csv(rows))
    manifest = "".join(
        f"{hashlib.sha256(text.encode()).hexdigest()}  {name}\n"
        for name, text in sorted(files.items())
    )
    files["MANIFEST.sha256"] = manifest
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as out:
        for name, text in files.items():
            # A fixed time: the same evidence makes the same archive.
            out.writestr(zipfile.ZipInfo(name, date_time=(2027, 1, 1, 0, 0, 0)), text)
    return buffer.getvalue()
