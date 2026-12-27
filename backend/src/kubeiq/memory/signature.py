"""What makes two incidents the same problem.

A signature is made of the workload, the kind of problem, the container and the reason the rules
give, with everything that differs between two times of one problem taken out: pod names, hashes,
image tags, versions, addresses, counts and times. It is built from the rules' finding, never from
a model's words, which differ every time.

Stored memories are found by this value, so it must stay the same from one KubeiQ version to the
next: ``tests/test_memory_signature.py`` pins it for real findings. A detector may only reword a
cause together with a change here that keeps the old value.
"""

import hashlib
import re

from pydantic import BaseModel

from kubeiq.detectors import applog
from kubeiq.detectors.commands import image_repository
from kubeiq.detectors.models import Finding, Incident

VERSION = "1"
MAX_REASON = 240

# The kind of problem says it all: the words around it only carry numbers and dates.
_KIND_IS_ENOUGH = {
    "OOMKilled",
    "NodeNotReady",
    "MemoryPressure",
    "DiskPressure",
    "PIDPressure",
    "NetworkUnavailable",
    "RolloutStuck",
    "ReplicasUnavailable",
    "NoReadyEndpoints",
    "ClusterDNSDown",
    "ClusterDNSDegraded",
    "CertificateExpiring",
    "JobDeadlineExceeded",
    "AutoscalerAtMax",
}

# The alphabet Kubernetes generates names from: no vowels, no 0, 1 or 3.
_SAFE = "[bcdfghjklmnpqrstvwxz2456789]"
_POD_SUFFIX = re.compile(rf"-{_SAFE}{{6,10}}-{_SAFE}{{5}}(?![\w-])")
_SHORT_SUFFIX = re.compile(rf"-(?=[a-z]*\d)(?=\d*[a-z]){_SAFE}{{5}}(?![\w-])")
_JOB_SUFFIX = re.compile(r"-(?:manual-)?\d{8,}(?![\w-])")

_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*"
_CLOCK = r"\d{1,2}:\d{2}:\d{2}(?:[.,]\d+)?"
_SOURCE = r"py|go|js|mjs|cjs|ts|jsx|tsx|java|kt|scala|rb|rs|php|c|cc|cpp|h|cs|ex|exs|sh"
_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r" \(the namespace has [^)]*\)"), ""),  # a hint beside the cause
    # Times: ISO, slashes, syslog, "21 Dec 2026", a clock on its own.
    (
        re.compile(
            rf"\d{{4}}[-/]\d{{2}}[-/]\d{{2}}(?:[T ]{_CLOCK})?(?:Z|\s?[+-]\d{{2}}:?\d{{2}}(?!\w))?"
        ),
        "#",
    ),
    (re.compile(rf"\b{_MONTH}\s+\d{{1,2}}\s+{_CLOCK}|\b\d{{1,2}} {_MONTH} \d{{4}}"), "#"),
    (re.compile(rf"(?<![\w.]){_CLOCK}"), "#"),
    # Identifiers: UUIDs, digests, pointers, ids of one request.
    (re.compile(r"(?i)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"), "#"),
    (re.compile(r"(?i)@?sha256:[0-9a-f]{6,64}|\b0x[0-9a-f]+"), "#"),
    (
        re.compile(
            r"(?i)\b((?:trace|span|request|req|correlation|session)[_.-]?id[\"']?\s*[:=]\s*)"
            r"[\"']?[\w-]+[\"']?"
        ),
        r"\1#",
    ),
    # Image tags. Never the port of an address, which follows "//" or has no slash before it.
    (re.compile(r"(?<!/)(/[a-z0-9][\w.-]*):(?=[\w.-]*[A-Za-z.])\w[\w.-]*"), r"\1"),
    # Addresses change with every pod, the port says which dependency it is.
    (re.compile(r"(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?![\w.]\d)"), "<ip>"),
    (re.compile(r"\[[0-9a-fA-F:]*::?[0-9a-fA-F:]+\](?=:\d)"), "<ip>"),
    (_POD_SUFFIX, ""),
    (_JOB_SUFFIX, ""),
    (_SHORT_SUFFIX, ""),
    (re.compile(r"(?i)(?<![0-9a-z])(?=[0-9a-f]*\d)(?=[0-9]*[a-f])[0-9a-f]{7,64}(?![\w])"), "#"),
    (re.compile(r"(?<![\w-])(?=[A-Za-z]*\d)(?=\d*[A-Za-z])[A-Za-z0-9]{20,}(?![\w-])"), "#"),
    # Where in the source it broke moves with every release.
    (re.compile(rf"(?i)(\.(?:{_SOURCE})):\d+(?::\d+)?"), r"\1:#"),
    (re.compile(r"(?<![\d.])v?\d+(?:\.\d+)+(?:-[A-Za-z0-9.]+)?(?!\w)"), "#"),
]
# Numbers that say what the problem is: ports, exit codes and HTTP statuses.
_TELLING = re.compile(
    r"(?i)\b(?:ports?|exit code|exit status|exited with(?: code)?|status(?: code)?|code|errno|"
    r"signal|returns|returned|http)\s*[:=]?\s*\d{1,5}(?!\w)"
    r"|(?<=[\w\])>]):\d{2,5}(?!\w)"
)
_NUMBER = re.compile(
    r"(?<![\w-])[-+]?\d+(?:[.,]\d+)?"
    r"(?:\s?(?:[kKMGTPE]i?B?|bytes|m|n|u|ns|us|µs|ms|s|h|d|%))?(?![\w])"
)
_EPHEMERAL = 32768  # a client port, new for every connection


class Signature(BaseModel):
    id: str  # the same problem on the same workload
    pattern: str  # the same problem on a workload of this name, wherever it runs
    type: str
    reason: str  # normalised, empty when the type says it all
    container: str | None = None
    certainty: int = 0  # how sure the rules were; see watch.service


def _hash(*parts: str) -> str:
    return hashlib.sha256("\n".join((VERSION, *parts)).encode()).hexdigest()[:32]


def stable_workload(ref: str) -> str:
    """The ref without what is generated: ``Job/shop/backup-29384710`` -> ``Job/shop/backup``."""
    kind = ref.split("/", 1)[0]
    if kind == "Job":
        return _JOB_SUFFIX.sub("", ref)
    if kind == "Pod":
        return _SHORT_SUFFIX.sub("", _POD_SUFFIX.sub("", ref))
    if kind == "ReplicaSet":
        return re.sub(rf"-{_SAFE}{{6,10}}$", "", ref)
    return ref


def normalise(text: str, names: dict[str, str] | None = None) -> str:
    """``names``: exact strings to replace first, e.g. the failing pod's own name."""
    for name in sorted(names or {}, key=len, reverse=True):
        text = re.sub(rf"(?<![\w.-]){re.escape(name)}(?![\w-])", (names or {})[name], text)
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    kept: list[str] = []

    def keep(match: re.Match[str]) -> str:
        token = match.group(0)
        if token.startswith(":") and int(token[1:]) >= _EPHEMERAL:
            return ":#"
        kept.append(token)
        return f"\x00{chr(0xE000 + len(kept) - 1)}\x00"  # out of the number rule's sight

    text = _NUMBER.sub("#", _TELLING.sub(keep, text))
    for index, token in enumerate(kept):
        text = text.replace(f"\x00{chr(0xE000 + index)}\x00", token)
    text = re.sub(r"#(?:\s*[+/]\s*#)+", "#", text)  # "0/3", "64 + 2": how many does not matter
    text = " ".join(text.lower().split())
    return text[:MAX_REASON].rstrip()


def _reason(incident: Incident) -> str:
    root = incident.root
    if root.type in _KIND_IS_ENOUGH:
        return ""
    if root.type == "Evicted":
        return str(root.details.get("resource") or "")
    text = root.cause or root.summary
    line = root.details.get("log_line")
    if isinstance(line, str) and text == applog.quote(line):
        text = applog.message(line)  # the quote is cut, and where depends on what is in it
    return normalise(text, _names(incident))


def _names(incident: Incident) -> dict[str, str]:
    root = incident.root
    names = {}
    for ref in (root.resource, *incident.affected):
        kind, _, rest = ref.partition("/")
        if kind == "Pod" and ref != incident.workload:
            names[rest.split("/")[-1]] = "<pod>"
        elif kind in {"Job", "Pod"}:
            names[rest.split("/")[-1]] = stable_workload(ref).split("/")[-1]
    node = root.details.get("node")
    if isinstance(node, str) and node:
        names[node] = "<node>"
    image = root.details.get("image")
    if isinstance(image, str) and image:
        names[image] = image_repository(image)
    return names


def signature_of(incident: Incident) -> Signature:
    root: Finding = incident.root
    container = root.details.get("container")
    container = container if isinstance(container, str) else None
    reason = _reason(incident)
    workload = stable_workload(incident.workload)
    parts = workload.split("/")
    what = (root.type, container or "", reason)
    return Signature(
        id=_hash(workload, *what),
        pattern=_hash(parts[0], parts[-1], *what),
        type=root.type[:64],
        reason=reason,
        container=container,
        certainty=int(root.certainty),
    )
