"""Check manifests before they reach a cluster (ADR 0032): pasted YAML, a file or an archive with
Kubernetes YAML, Helm charts or Terraform, and the YAML of an edit in Cluster Manager.

The scanners run confined (``confine.py``): no network, only the uploaded files, limited time and
memory, and none of the server's settings or credentials. The files live in a folder of their own
for the length of the check. Only what the scanners say about them is returned, without the source
lines and masked like everything else; nothing is stored.
"""

import asyncio
import json
import re
import shutil
import sys
import tempfile
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from kubeiq.core.manifest_checks import CheckError, ManifestCheck, Problem
from kubeiq.products.security import confine, kubelinter, merge, runner, tools, trivy, uploads
from kubeiq.products.security.models import (
    Check,
    Finding,
    ScanResult,
    Target,
    ToolRun,
    severity_of,
)
from kubeiq.products.security.tools import ToolError
from kubeiq.security.redaction import redact

SECONDS = 45  # per scanner, also of processor time
MEMORY_MB = 2048  # address space; a scan needs about 1.1 GB of it, most of it never touched
REPORT_MB = 30
MAX_FINDINGS = 2000
MAX_NAMED = 50  # files named as not checked
STALE_SECONDS = 3600
AT_ONCE = 2
_slots = asyncio.Semaphore(AT_ONCE)

# Kinds Trivy names in lower case in some of its messages.
_KINDS = {
    k.lower(): k
    for k in (
        "Pod Deployment StatefulSet DaemonSet ReplicaSet Job CronJob Service Ingress ConfigMap "
        "Role ClusterRole RoleBinding ClusterRoleBinding ServiceAccount NetworkPolicy"
    ).split()
}
_NAMED = re.compile(
    rf"\b['\"]?({'|'.join(_KINDS)})['\"]? ['\"]([a-z0-9][a-z0-9.:-]*)['\"]", re.IGNORECASE
)
_UNREADABLE = re.compile(r'\bfile_path="([^"]+)"')


class BusyError(RuntimeError):
    pass


class NotChecked(BaseModel):
    file: str
    reason: str


class ManifestReport(BaseModel):
    findings: list[Finding] = Field(default_factory=list)
    checked: int = 0  # files a scanner understood
    not_checked: list[NotChecked] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    tools: list[ToolRun] = Field(default_factory=list)


def _work() -> Path:
    """Where uploads live during a check, outside the shared /tmp. What a killed KubeiQ left there
    is removed by the next check."""
    root = tools.home() / "work"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    for old in root.iterdir():
        if time.time() - old.stat().st_mtime > STALE_SECONDS:
            shutil.rmtree(old, ignore_errors=True)
    return root


def _confined(command: list[str], source: Path, work: Path, strict: bool) -> list[str]:
    return [
        sys.executable,
        "-I",
        str(Path(confine.__file__)),
        "--read",
        str(source),
        "--write",
        str(work),
        "--memory-mb",
        str(MEMORY_MB),
        "--seconds",
        str(SECONDS),
        "--file-mb",
        str(REPORT_MB),
        "--files",
        "required" if strict else "if-possible",
        "--",
        *command,
    ]


def trivy_command(binary: Path, source: Path, output: Path, kinds: list[str]) -> list[str]:
    return [
        str(binary),
        "config",
        "--config",
        "",  # never a trivy.yaml or .trivyignore someone uploaded
        "--ignorefile",
        "",
        "--format",
        "json",
        "--misconfig-scanners",
        ",".join(kinds),
        "--skip-check-update",  # the checks inside the pinned binary; there is no network
        "--skip-version-check",
        "--disable-telemetry",
        "--timeout",
        f"{SECONDS}s",
        "--cache-dir",
        str(output.parent / "cache"),
        "--output",
        str(output),
        str(source),
    ]


def _environment(work: Path) -> dict[str, str]:
    """Nothing of the server's own environment, and no folder to find a program in."""
    empty = work / "bin"
    empty.mkdir(exist_ok=True)
    return {
        "PATH": str(empty),
        "HOME": str(work),
        "TMPDIR": str(work),
        "GOMEMLIMIT": "768MiB",
        "GOMAXPROCS": "2",
    }


async def _run(command: list[str], source: Path, work: Path, strict: bool, output: Path) -> str:
    """Run a scanner and return what it logged. ``output`` is its report: a file it writes, or
    ``stdout`` in its folder for one that only prints."""
    stdout = await asyncio.to_thread(open, work / "stdout", "wb")
    try:
        code, log = await runner.run_process(
            _confined(command, source, work, strict),
            _environment(work),
            SECONDS + 5,
            cwd=work,
            stdout=stdout,
        )
    except TimeoutError as exc:
        raise ToolError(f"The check took longer than {SECONDS} seconds and was stopped") from exc
    finally:
        stdout.close()
    if await asyncio.to_thread(_size, output) == 0:
        if code == confine.CANNOT_CONFINE and strict:
            raise ToolError(
                "This server cannot isolate the check of Helm charts and Terraform, which needs "
                "Linux 5.13 or later with Landlock. Plain Kubernetes YAML can still be checked"
            )
        if code == confine.CANNOT_CONFINE:
            raise ToolError("This server cannot isolate the scanner, so it was not started")
        raise ToolError("The scanner stopped: the files need more time or memory than is allowed")
    return log


def _size(path: Path) -> int:
    return path.stat().st_size if path.is_file() else 0


# --- What a scanner said about which object -----------------------------------------------------


class _Objects:
    """The object written at a line of a YAML file, from its text alone. The files are hostile, so
    nothing here parses them; a wrong guess shows a wrong name and no more."""

    def __init__(self, text: str) -> None:
        self.starts: list[tuple[int, Target | None]] = []
        lines = text.splitlines()
        start = 0
        for i, line in enumerate([*lines, "---"]):
            if line.startswith("---"):
                self.starts.append((start + 1, _object(lines[start:i])))
                start = i + 1

    def at(self, line: int | None) -> Target | None:
        found = [t for start, t in self.starts if line is not None and start <= line]
        if found:
            return found[-1]
        objects = [t for _, t in self.starts if t]
        return objects[0] if len(objects) == 1 else None


_KIND = re.compile(r"^\s{0,2}[\"']?kind[\"']?\s*:\s*[\"']?([A-Za-z]{1,63})\b")
_META = re.compile(r"^(\s{0,2})[\"']?metadata[\"']?\s*:(.*)$")


def _value(name: str, text: str) -> str | None:
    found = re.search(
        rf"(?:^|[{{,\s])[\"']?{name}[\"']?\s*:\s*[\"']?([A-Za-z0-9][\w.:-]{{0,252}})", text
    )
    return found.group(1) if found else None


def _object(lines: list[str]) -> Target | None:
    kind, block = None, ""
    inside: int | None = None
    level: int | None = None
    for raw in lines:
        line = raw[:2000]
        if kind is None and (found := _KIND.match(line)):
            kind = found.group(1)
        if inside is not None:
            indent = len(line) - len(line.lstrip())
            if line.strip() and indent <= inside:
                inside = None
            elif line.strip() and (level is None or indent == level) and len(block) < 8000:
                level, block = indent, f"{block}\n{line}"  # not the names among its labels
        if inside is None and not block and (found := _META.match(line)):
            inside, block = len(found.group(1)), found.group(2)
    name = _value("name", block)
    if not kind or not name:
        return None
    return Target(kind=kind, name=name, namespace=_value("namespace", block))


def _named(message: str) -> Target | None:
    found = _NAMED.search(message)
    return Target(kind=_KINDS[found.group(1).lower()], name=found.group(2)) if found else None


def parse_trivy(
    report: dict[str, Any], source: Path, files: set[str]
) -> tuple[ScanResult, set[str]]:
    """Findings, and the files Trivy understood. Results about anything but an uploaded file are
    dropped: Terraform can name a module outside its folder."""
    result = ScanResult()
    understood: set[str] = set()
    for item in report.get("Results") or []:
        name, kind = str(item.get("Target") or ""), item.get("Type")
        if kind == "terraform":
            understood |= {f for f in files if f.endswith((".tf", ".tf.json"))}
        if name not in files:
            continue
        understood.add(name)
        objects = None
        if kind == "kubernetes":
            objects = _Objects((source / name).read_text(errors="replace"))
        failed = [
            m for m in item.get("Misconfigurations") or [] if m.get("Status", "FAIL") == "FAIL"
        ]
        # A rendered chart has no lines to go by: a file whose messages name one object is about it.
        named = {t.ref: t for m in failed if (t := _named(str(m.get("Message") or "")))}
        only = next(iter(named.values())) if len(named) == 1 else None
        for m in failed:
            cause = m.get("CauseMetadata") or {}
            line = cause.get("StartLine") or None
            check_id = trivy.normalize_id(m.get("ID") or m.get("AVDID") or "")
            message = str(m.get("Message") or "")
            target = (objects.at(line) if objects else None) or _named(message) or only
            if kind == "terraform":
                target = Target(kind="Terraform", name=str(cause.get("Resource") or name)[:253])
            target = target or Target(kind="File", name=name)
            within = target.model_copy(update={"namespace": target.namespace or "default"})
            result.findings.append(
                Finding(
                    key=f"trivy:{check_id}:{name}:{target.ref}:{message}",
                    title=m.get("Title") or check_id,
                    severity=severity_of(m.get("Severity")),
                    category="infrastructure"
                    if kind == "terraform"
                    else trivy.category(check_id, within),
                    target=target,
                    checks=[Check(tool="trivy", id=check_id, name=m.get("Title") or check_id)],
                    description=" ".join(x for x in (m.get("Description"), message) if x),
                    remediation=m.get("Resolution") or "",
                    file=name,
                    line=line,
                )
            )
    return result, understood


def _within(path: str | None, source: Path, files: set[str]) -> str | None:
    """A scanner's path as one of the uploaded files, or None."""
    if not path:
        return None
    for root in (source, source.resolve()):
        if path.startswith(f"{root}/"):
            path = path[len(str(root)) + 1 :]
    return path if path in files else None


def _combine(findings: list[Finding]) -> list[Finding]:
    """Merged like a cluster scan's findings, but only within one file."""
    by_file: dict[str, list[Finding]] = {}
    for finding in findings:
        by_file.setdefault(finding.file or "", []).append(finding)
    merged = [f for group in by_file.values() for f in merge.merge_findings(group)]
    for f in merged:
        f.key = f"{f.file}:{f.line}:{f.key}"[:2000]
        f.title, f.description = redact(f.title), redact(f.description)[:2000]
        f.remediation = redact(f.remediation)[:1000]
    return merge.rank(merged, [], set())[:MAX_FINDINGS]


def _left_out(files: list[str], understood: set[str], unreadable: set[str]) -> list[NotChecked]:
    """Files that look like manifests and that no scanner took. A file that is skipped in silence
    would look like one without problems."""
    charts = {f.rsplit("/", 1)[0] if "/" in f else "" for f in files if _leaf(f) == "Chart.yaml"}
    found: list[NotChecked] = []
    for file in files:
        if file in understood and file not in unreadable:
            continue
        chart = next((c for c in charts if not c or file.startswith(f"{c}/")), None)
        if chart is not None:
            inside = file[len(chart) + 1 :] if chart else file
            if not inside.startswith("templates/") or not file.endswith((".yaml", ".yml")):
                continue  # values, helpers and the like shape the templates
            reason = "The chart's defaults render nothing from it, or it could not be rendered"
        elif file in unreadable:
            reason = "It could not be read"
        elif file.endswith((".yaml", ".yml", ".json", ".tf")):
            reason = "Not recognised as Kubernetes, Helm or Terraform"
        else:
            continue
        found.append(NotChecked(file=file, reason=reason))
    return found


def _leaf(path: str) -> str:
    return path.rsplit("/", 1)[-1]


def _kinds(files: list[str]) -> list[str]:
    kinds = []
    if any(f.endswith((".yaml", ".yml", ".json")) for f in files):
        kinds.append("kubernetes")
    if any(_leaf(f) == "Chart.yaml" for f in files):
        kinds.append("helm")
    if any(f.endswith((".tf", ".tf.json")) for f in files):
        kinds.append("terraform")
    return kinds


async def _trivy(
    binary: Path, source: Path, work: Path, files: list[str]
) -> tuple[Any, set[str], bool]:
    kinds = _kinds(files)
    output = work / "trivy.json"
    strict = kinds != ["kubernetes"]
    log = await _run(trivy_command(binary, source, output, kinds), source, work, strict, output)
    errors = [line for line in log.splitlines() if "ERROR" in line]
    unreadable = {m.group(1) for line in errors for m in _UNREADABLE.finditer(line)}
    modules = any("Failed to load module" in line for line in errors)
    report = await asyncio.to_thread(_load, output)
    result, understood = await asyncio.to_thread(parse_trivy, report, source, set(files))
    return (result, understood), unreadable, modules


def _load(path: Path) -> dict[str, Any]:
    try:
        report = json.loads(path.read_bytes())
    except ValueError as exc:
        raise ToolError("The scanner's answer could not be read") from exc
    return report if isinstance(report, dict) else {}


async def _kube_linter(
    binary: Path, source: Path, work: Path, files: list[str]
) -> tuple[ScanResult, str]:
    # It ends with an error code when it finds something; the report counts.
    command = [str(binary), "lint", "--format", "json", str(source)]
    strict = any(_leaf(f) == "Chart.yaml" for f in files)
    output = work / "stdout"
    await _run(command, source, work, strict, output)
    result, version = kubelinter.parse(await asyncio.to_thread(_load, output))
    kept = []
    for finding in result.findings:
        finding.file = _within(finding.file, source, set(files))
        if finding.file is not None:
            kept.append(finding)
    result.findings = kept
    return result, version


async def _check(source: Path, base: Path, files: list[str]) -> ManifestReport:
    """Run the scanners. The findings are still as each scanner reported them."""
    report = ManifestReport()
    understood: set[str] = set()
    unreadable: set[str] = set()
    started = time.monotonic()
    binary = tools.resolve("trivy") or await tools.install("trivy")
    work = base / "trivy"
    work.mkdir()
    (result, understood), unreadable, modules = await _trivy(binary, source, work, files)
    report.findings += result.findings
    seconds = round(time.monotonic() - started, 1)
    version = "" if tools.override("trivy") else tools.REGISTRY["trivy"].version
    report.tools.append(ToolRun(tool="trivy", version=version, ok=True, seconds=seconds))
    if modules:
        report.notes.append(
            "Terraform modules from outside the upload were not loaded: KubeiQ downloads nothing "
            "an upload names. What they create was not checked"
        )
    if any(f.endswith((".yaml", ".yml", ".json")) for f in files):
        started = time.monotonic()
        try:
            if (linter := tools.kube_linter()) is not None:
                work = base / "kubelinter"
                work.mkdir()
                result, version = await _kube_linter(linter, source, work, files)
                report.findings += result.findings
                understood |= {f.file for f in result.findings if f.file}
                seconds = round(time.monotonic() - started, 1)
                report.tools.append(
                    ToolRun(tool="kubelinter", version=version, ok=True, seconds=seconds)
                )
        except (ToolError, OSError) as exc:
            # One scanner that fails does not lose what the other found.
            report.tools.append(ToolRun(tool="kubelinter", version="", ok=False, error=str(exc)))
    report.checked = len(understood - unreadable)
    left = _left_out(files, understood, unreadable)
    report.not_checked = left[:MAX_NAMED]
    if len(left) > MAX_NAMED:
        report.notes.append(f"{len(left) - MAX_NAMED} more files were not checked")
    return report


@asynccontextmanager
async def _folder() -> AsyncIterator[Path]:
    """A folder for one check, gone afterwards. ``BusyError`` when too many run already."""
    if _slots.locked():
        raise BusyError("Other checks are running. Try again in a moment")
    async with _slots:
        root = await asyncio.to_thread(_work)
        base = Path(await asyncio.to_thread(tempfile.mkdtemp, prefix="check-", dir=root))
        try:
            yield base
        finally:
            await asyncio.shield(asyncio.to_thread(shutil.rmtree, base, ignore_errors=True))


async def scan(name: str, data: bytes) -> ManifestReport:
    """Check one upload. ``uploads.UploadError`` when it is refused, ``ToolError`` when the check
    could not run."""
    async with _folder() as base:
        source = base / "files"
        await asyncio.to_thread(source.mkdir)
        unpacked = await asyncio.to_thread(uploads.unpack, name, data, source)
        report = await _check(source, base, unpacked.files)
    report.findings = await asyncio.to_thread(_combine, report.findings)
    report.not_checked = [
        *(NotChecked(file=f, reason="Larger than 1 MB") for f in unpacked.large[:MAX_NAMED]),
        *report.not_checked,
    ]
    if unpacked.links:
        report.notes.append(f"{unpacked.links} links or special files were left out of the check")
    if unpacked.archives:
        report.notes.append(
            f"{unpacked.archives} archives inside the upload were not opened, such as a chart's "
            "packed dependencies"
        )
    return report


BEFORE, AFTER = "before.yaml", "after.yaml"


async def check_edit(after: str, before: str | None) -> ManifestCheck:
    """The problems of one object's YAML, and which of them the edit brings. This is what Cluster
    Manager shows before a change; it is registered in ``core.manifest_checks``."""
    try:
        async with _folder() as base:
            source = base / "files"
            await asyncio.to_thread(source.mkdir)
            texts = {AFTER: after} | ({BEFORE: before} if before else {})
            for name, text in texts.items():
                await asyncio.to_thread((source / name).write_text, text)
            report = await _check(source, base, list(texts))
    except (BusyError, ToolError, OSError) as exc:
        raise CheckError(str(exc)) from exc
    if any(n.file == AFTER for n in report.not_checked):
        raise CheckError("The scanner does not know this kind of object")

    def facts(finding: Finding) -> tuple[str, str]:
        return finding.checks[0].id, finding.description

    old = {facts(f) for f in report.findings if f.file == BEFORE}
    now = [f for f in report.findings if f.file == AFTER]
    return ManifestCheck(
        added=_problems([f for f in now if facts(f) not in old]) if before else [],
        present=_problems([f for f in now if not before or facts(f) in old]),
        compared=before is not None,
    )


def _problems(findings: list[Finding]) -> list[Problem]:
    return [
        Problem(title=f.title, severity=f.severity, detail=f.description, line=f.line)
        for f in _combine(findings)
    ]
