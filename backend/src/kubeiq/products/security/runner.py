"""Run the scanners against one cluster (ADR 0016).

Each scanner runs as its own process with a throwaway home directory and a kubeconfig that
points at the read-only ``ScanProxy``: no real credentials on disk, no ~/.kube fallback, no
writes, no Secrets. Its JSON report is parsed into the common models.
"""

import asyncio
import contextlib
import hashlib
import json
import os
import tempfile
import time
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import IO, Any

import yaml
from kubernetes.client import ApiClient

from kubeiq.core.config import get_settings
from kubeiq.core.egress_gate import EgressGate
from kubeiq.products.security import kubescape, registry_access, tools, trivy
from kubeiq.products.security.models import ScanResult, ToolRun
from kubeiq.products.security.proxy import ScanProxy
from kubeiq.settings.registries import Credential

Progress = Callable[[str], Awaitable[None]]
_ERROR_TAIL = 600
MAX_REPORT_BYTES = 200 * 1024 * 1024


def cache_dir(name: tools.ToolName) -> Path:
    path = tools.home() / "cache" / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def trivy_command(binary: Path, kubeconfig: Path, output: Path, minutes: int) -> list[str]:
    return [
        str(binary),
        "k8s",
        "--kubeconfig",
        str(kubeconfig),
        "--format",
        "json",
        "--report",
        "all",
        "--scanners",
        "vuln,misconfig,rbac",
        "--disable-node-collector",  # it would start a Job on a node: a write
        "--exclude-owned",  # report on the Deployment, not each ReplicaSet and Pod
        "--exclude-kinds",
        "Secret",
        "--image-src",
        "remote",  # read images from their registries, never a local Docker daemon
        "--cache-dir",
        str(cache_dir("trivy")),
        "--timeout",
        f"{minutes}m",
        "--parallel",
        "3",
        "--quiet",
        "--output",
        str(output),
    ]


def kubescape_command(binary: Path, kubeconfig: Path, output: Path) -> list[str]:
    return [
        str(binary),
        "scan",
        "framework",
        ",".join(kubescape.FRAMEWORKS),
        "--kubeconfig",
        str(kubeconfig),
        "--format",
        "json",
        "--output",
        str(output),
        "--keep-local",  # never send results to a vendor's service
        "--exclude-kinds",
        "Secret",
        "--cache-dir",
        str(cache_dir("kubescape")),
        "--logger",
        "error",
    ]


async def run_process(
    command: list[str],
    env: dict[str, str],
    seconds: float,
    cwd: Path | None = None,
    stdout: IO[bytes] | None = None,
) -> tuple[int, str]:
    process = await asyncio.create_subprocess_exec(
        *command,
        env=env,
        cwd=cwd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=stdout or asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await asyncio.wait_for(process.communicate(), timeout=seconds)
    except TimeoutError:
        process.kill()
        await process.wait()
        raise
    except asyncio.CancelledError:
        process.kill()
        await process.wait()
        raise
    return process.returncode or 0, stderr.decode(errors="replace")


def read_report(name: tools.ToolName, output: Path) -> ScanResult:
    """Parse a scanner's report file. Refuses a file too large to hold in memory safely."""
    size = output.stat().st_size
    if size > MAX_REPORT_BYTES:
        raise tools.ToolError(
            f"The {name} report is {size // (1024 * 1024)} MB, over the "
            f"{MAX_REPORT_BYTES // (1024 * 1024)} MB limit. Scan fewer namespaces at a time"
        )
    report: dict[str, Any] = json.loads(output.read_bytes())
    if name == "trivy":
        return trivy.parse(report)
    return kubescape.parse(report, kubescape.control_texts(cache_dir("kubescape")))


def rules_edition(name: tools.ToolName) -> str | None:
    """Which rules the scanner used. Both download them, so they change without its version
    changing, and a new rule finds "new" problems that were always there (compare.py)."""
    try:
        if name == "trivy":
            data = json.loads((cache_dir("trivy") / "policy" / "metadata.json").read_bytes())
            return str(data.get("Digest") or "")[:100] or None
        files = sorted(cache_dir("kubescape").glob("*.json"))
        digest = hashlib.sha256()
        for path in files:
            digest.update(path.name.encode() + path.read_bytes())
        return digest.hexdigest() if files else None
    except (OSError, ValueError, AttributeError):
        return None


def _error(stderr: str, code: int) -> str:
    lines = [line for line in stderr.strip().splitlines() if line.strip()]
    tail = " ".join(lines[-3:])[-_ERROR_TAIL:]
    return tail or f"exited with code {code}"


async def scan(
    api: ApiClient,
    cluster_name: str,
    which: tuple[tools.ToolName, ...],
    progress: Progress,
    credentials: Sequence[Credential] = (),
) -> tuple[list[ScanResult], list[ToolRun], dict[str, int]]:
    """Run each scanner in turn. One failing scanner does not stop the other. ``credentials`` are
    for the registries of private images; only Trivy, which reads images, gets them."""
    logins = list(credentials)
    minutes = get_settings().security_scan_minutes
    results: list[ScanResult] = []
    runs: list[ToolRun] = []
    with (
        tempfile.TemporaryDirectory(prefix="kubeiq-scan-") as folder,
        ScanProxy(api, cluster_name) as proxy,
        contextlib.ExitStack() as stack,
    ):
        gate = stack.enter_context(EgressGate()) if get_settings().hosted else None
        work = Path(folder)
        kubeconfig = work / "kubeconfig"
        kubeconfig.write_text(yaml.safe_dump(proxy.kubeconfig()))
        os.chmod(kubeconfig, 0o600)
        (work / "home").mkdir()
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(work / "home"),
            "KUBECONFIG": str(kubeconfig),
            "TMPDIR": str(work),
        }
        registry_env = registry_access.prepare(logins, work)
        if gate is not None:  # KubeiQ Cloud: the scanners reach public addresses, through us
            env |= gate.environment()
        for name in which:
            tool = tools.REGISTRY[name]
            started = time.monotonic()
            try:
                binary = tools.resolve(name)
                if binary is None:
                    await progress(f"Installing {name} {tool.version}")
                    binary = await tools.install(name)
                await progress(
                    "Checking images for vulnerabilities and settings with Trivy"
                    if name == "trivy"
                    else "Checking the cluster against NSA, MITRE and CIS with Kubescape"
                )
                output = work / f"{name}.json"
                command = (
                    trivy_command(binary, kubeconfig, output, minutes)
                    if name == "trivy"
                    else kubescape_command(binary, kubeconfig, output)
                )
                reads_images = name == "trivy"
                if reads_images:
                    command += registry_access.arguments(logins)
                code, stderr = await run_process(
                    command, env | (registry_env if reads_images else {}), minutes * 60 + 60
                )
                stderr = registry_access.scrub(stderr, logins)
                if not output.is_file():
                    raise tools.ToolError(_error(stderr, code))
                # A report can be tens of megabytes: read and parse it off the event loop.
                result = await asyncio.to_thread(read_report, name, output)
                if reads_images:
                    result.images_failed = trivy.failed_images(stderr)
                results.append(result)
                rules = await asyncio.to_thread(rules_edition, name)
                runs.append(ToolRun(tool=name, version=tool.version, ok=True, rules=rules))
            except TimeoutError:
                runs.append(
                    ToolRun(
                        tool=name,
                        version=tool.version,
                        ok=False,
                        error=f"Took longer than {minutes} minutes",
                    )
                )
            except ValueError:  # not the JSON it should be
                error = _error(stderr, code) if stderr.strip() else "Its report could not be read"
                runs.append(ToolRun(tool=name, version=tool.version, ok=False, error=error))
            except (tools.ToolError, OSError) as exc:
                runs.append(ToolRun(tool=name, version=tool.version, ok=False, error=str(exc)))
            runs[-1].seconds = round(time.monotonic() - started, 1)
        refused = dict(proxy.refused)
        if gate is not None and gate.refused:
            names = ", ".join(sorted(gate.refused)[:5])
            more = len(gate.refused) - 5
            await progress(
                "Not scanned, because KubeiQ Cloud reaches public registries only: "
                f"{names}{f' and {more} more' if more > 0 else ''}"
            )
    return results, runs, refused
