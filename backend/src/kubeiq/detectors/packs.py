"""Detector packs: rules a team or the community writes as YAML, with no code (ADR 0058).

A pack is a file of rules. A rule says which problem it recognises by conditions on a closed
list of evidence fields, and what to tell the reader: the cause and the fix, as fixed text.
There is nothing to run in a rule: no code, no expressions, no templates, no regular
expressions. A condition is an exact value or a plain piece of text to find, so the worst a bad
pack can do is say something wrong about a pod, and it cannot read or change anything.

Packs are read once at start from the folder an admin names with ``KUBEIQ_DETECTOR_PACKS_DIR``.
A pack with a mistake is left out as a whole and the mistake is logged with its file and field,
so half a pack never runs. The format is in ``docs/detector-packs.md``.
"""

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from loguru import logger
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, model_validator

from kubeiq.collectors.models import ContainerSnapshot, EvidenceBundle, PodSnapshot
from kubeiq.detectors.helpers import events_for, logs_for, workload_of
from kubeiq.detectors.models import Certainty, Finding, Severity

MAX_FILES = 50
MAX_BYTES = 256 * 1024
MAX_RULES = 100
MAX_VALUES = 20  # values of one condition
MAX_FINDINGS = 200  # of all packs in one scan

_NAME = r"^[a-z0-9][a-z0-9-]{1,47}$"
_TYPE = r"^[A-Z][A-Za-z0-9]{2,47}$"
_CERTAINTY = {"low": Certainty.LOW, "medium": Certainty.MEDIUM, "high": Certainty.HIGH}


def _as_list(value: Any) -> Any:
    return [value] if isinstance(value, str | int) and not isinstance(value, bool) else value


def _plain(value: Any) -> Any:
    """Pack text as it is kept: nothing that is not printable. A line break or a tab becomes a
    space; other control characters and the invisible ones that reorder or hide text (bidi
    overrides, zero-width marks) go, so what a reader sees is what the rule says."""
    if not isinstance(value, str):
        return value
    return "".join(c if c.isprintable() else " " if c in "\n\r\t" else "" for c in value).strip()


Plain = BeforeValidator(_plain)
Text = Annotated[str, Plain, Field(min_length=1, max_length=200)]
Texts = Annotated[list[Text], BeforeValidator(_as_list), Field(min_length=1, max_length=MAX_VALUES)]
Codes = Annotated[
    list[Annotated[int, Field(ge=0, le=255)]],
    BeforeValidator(_as_list),
    Field(min_length=1, max_length=MAX_VALUES),
]


class Match(BaseModel):
    """Conditions on one container of one pod that is not healthy. Every condition given must
    hold; a condition with several values holds when any of them does."""

    model_config = ConfigDict(extra="forbid")

    # Why the container waits or ended, now or the last time: "CrashLoopBackOff", "OOMKilled".
    container_reason: Texts | None = None
    exit_code: Codes | None = None  # now or the last time
    log_contains: Texts | None = None  # in the lines KubeiQ collected, any letter case
    event_reason: Texts | None = None  # of an event about the pod: "FailedMount"
    event_contains: Texts | None = None  # in the message of an event about the pod
    # These two only narrow a rule down; they cannot be its only conditions.
    image_contains: Texts | None = None
    pod_labels: dict[Text, Text] | None = Field(default=None, max_length=10)

    @model_validator(mode="after")
    def _says_something(self) -> "Match":
        signs = (
            self.container_reason,
            self.exit_code,
            self.log_contains,
            self.event_reason,
            self.event_contains,
        )
        if not any(signs):
            raise ValueError(
                "give at least one of container_reason, exit_code, log_contains, event_reason "
                "or event_contains"
            )
        return self


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=_NAME)
    type: str = Field(pattern=_TYPE)  # the kind of problem, as reports and runbooks name it
    severity: Literal["critical", "warning", "info"] = "warning"
    certainty: Literal["low", "medium", "high"] = "medium"
    match: Match
    summary: Annotated[str | None, Plain] = Field(default=None, min_length=1, max_length=200)
    cause: Annotated[str, Plain] = Field(min_length=1, max_length=300)
    fix: Annotated[str, Plain] = Field(min_length=1, max_length=600)


class Pack(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=_NAME)
    version: Annotated[Annotated[str, Field(max_length=32)] | int, Plain] = "1"
    description: Annotated[str | None, Plain] = Field(default=None, max_length=500)
    rules: list[Rule] = Field(min_length=1, max_length=MAX_RULES)

    @model_validator(mode="after")
    def _ids_once(self) -> "Pack":
        ids = [rule.id for rule in self.rules]
        if twice := sorted({i for i in ids if ids.count(i) > 1}):
            raise ValueError(f"rule id used more than once: {', '.join(twice)}")
        return self


class Loaded(BaseModel):
    packs: list[Pack] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)  # "file: field: what is wrong"

    @property
    def rules(self) -> int:
        return sum(len(pack.rules) for pack in self.packs)


def parse(text: str) -> Pack:
    """A pack from YAML text. Raises ValueError with the field and what is wrong with it."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f"line {mark.line + 1}: " if mark is not None else ""
        raise ValueError(
            f"{where}not valid YAML ({getattr(exc, 'problem', None) or 'syntax'})"
        ) from exc
    if not isinstance(data, dict):
        raise ValueError("a pack is a mapping with name and rules")
    try:
        return Pack.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"]) or "pack"
        more = f" (and {exc.error_count() - 1} more)" if exc.error_count() > 1 else ""
        raise ValueError(f"{where}: {first['msg']}{more}") from exc


def load(directory: str | Path | None) -> Loaded:
    """Every pack of a folder. Never raises: what cannot be used is in ``errors``."""
    loaded = Loaded()
    if not directory:
        return loaded
    folder = Path(directory)
    if not folder.is_dir():
        loaded.errors.append(f"{folder}: not a folder KubeiQ can read")
        return loaded
    files = sorted(p for p in folder.iterdir() if p.suffix in (".yaml", ".yml") and p.is_file())
    if len(files) > MAX_FILES:
        loaded.errors.append(f"{folder}: more than {MAX_FILES} packs, the rest are left out")
    seen: set[str] = set()
    for path in files[:MAX_FILES]:
        try:
            if path.stat().st_size > MAX_BYTES:
                raise ValueError(f"larger than {MAX_BYTES // 1024} KiB")
            pack = parse(path.read_text(encoding="utf-8"))
            if pack.name in seen:
                raise ValueError(f"name: another pack is already called {pack.name}")
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            loaded.errors.append(f"{path.name}: {exc}")
            continue
        seen.add(pack.name)
        loaded.packs.append(pack)
    return loaded


@lru_cache(maxsize=4)
def _cached(directory: str) -> Loaded:
    loaded = load(directory)
    for error in loaded.errors:
        logger.error("Detector pack left out. {}", error)
    if loaded.packs:
        names = ", ".join(f"{pack.name} {pack.version}" for pack in loaded.packs)
        logger.info("Detector packs: {} ({} rules)", names, loaded.rules)
    return loaded


def active() -> Loaded:
    """The packs of the folder in the settings, read once."""
    from kubeiq.core.config import get_settings

    directory = get_settings().detector_packs_dir
    return _cached(directory) if directory else Loaded()


def _any_in(needles: list[str], haystacks: list[str]) -> int | None:
    """The index of the first text that holds one of the needles, any letter case."""
    lowered = [needle.lower() for needle in needles]
    for index, text in enumerate(haystacks):
        low = text.lower()
        if any(needle in low for needle in lowered):
            return index
    return None


def _matches(
    match: Match, bundle: EvidenceBundle, pod: PodSnapshot, container: ContainerSnapshot
) -> list[str] | None:
    """The evidence a rule's conditions hold on, or None when one does not hold."""
    evidence: list[str] = []
    if match.pod_labels and any(pod.labels.get(k) != v for k, v in match.pod_labels.items()):
        return None
    if match.image_contains and _any_in(match.image_contains, [container.image]) is None:
        return None
    if match.container_reason and not (
        {container.reason, container.last_reason} & set(match.container_reason)
    ):
        return None
    if match.exit_code and not (
        {container.exit_code, container.last_exit_code} & set(match.exit_code)
    ):
        return None
    if match.log_contains:
        for excerpt in logs_for(bundle, pod, container.name):
            line = _any_in(match.log_contains, excerpt.lines)
            if line is not None:
                # The same form the built-in rules use, so the report can show the line.
                evidence.append(
                    f"{excerpt.ref}{'@previous' if excerpt.previous else ''}#L{line + 1}"
                )
                break
        else:
            return None
    if match.event_reason or match.event_contains:
        events = [
            e
            for e in events_for(bundle, pod.ref)
            if (not match.event_reason or e.reason in match.event_reason)
            and (not match.event_contains or _any_in(match.event_contains, [e.message]) is not None)
        ]
        if not events:
            return None
        evidence += [e.ref for e in events[:3]]
    return evidence or [pod.ref]


def _advice(pack: str, fix: str) -> str:
    """A pack's fix as the reader gets it: words, with where they come from. It has no commands
    (KubeiQ builds those itself, from evidence), and backticks go so that nothing in it is shown
    as code, which is how a command KubeiQ built looks."""
    return f"From the detector pack {pack}: {fix.replace('`', "'")}"


def findings(bundle: EvidenceBundle, packs: list[Pack]) -> list[Finding]:
    """What the packs' rules recognise: at most one finding per rule and pod."""
    found: list[Finding] = []
    for pack in packs:
        for rule in pack.rules:
            for pod in bundle.pods:
                if not pod.unhealthy or len(found) >= MAX_FINDINGS:
                    continue
                for container in pod.containers:
                    evidence = _matches(rule.match, bundle, pod, container)
                    if evidence is None:
                        continue
                    found.append(
                        Finding(
                            detector=f"pack:{pack.name}/{rule.id}",
                            type=rule.type,
                            severity=Severity(rule.severity),
                            resource=pod.ref,
                            workload=workload_of(pod),
                            summary=rule.summary or rule.cause,
                            cause=rule.cause,
                            certainty=_CERTAINTY[rule.certainty],
                            fix=_advice(pack.name, rule.fix),
                            evidence=evidence,
                            details={"container": container.name, "pack": pack.name},
                        )
                    )
                    break
    return found
