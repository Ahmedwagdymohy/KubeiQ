"""What a crashed app said about itself, when no known pattern explains the crash.

The decisive line of the log (a panic, a fatal error, a failed step) is the best root cause
rules can give: it is the app's own words, quoted, never interpreted.
"""

import re

from kubeiq.collectors.models import ContainerSnapshot, PodSnapshot

_STRONG = re.compile(r"(?i)\b(panic|fatal|exception|traceback|aborted|segfault)\b")
_WEAK = re.compile(
    r"(?i)\b(error|failed|failure|invalid|cannot|could not|unable|denied|refused|timeout)\b"
)
# Leading noise: timestamps, levels, logger names.
_PREFIX = re.compile(
    r"^(?:\[?\d{4}-\d{2}-\d{2}[T ][\d:.,]+(?:Z|[+-]\d{2}:?\d{2})?\]?\s*)?"
    r"(?:\[?(?:ERROR|ERR|FATAL|PANIC|CRITICAL|WARN|WARNING|INFO)\]?[:\s-]*)?"
    r"(?:(?:panic|fatal error|fatal|error|Error)\s*:\s*)?"
)
_CONFIG = re.compile(r"(?i)\b(config|configuration|setting|settings|validation|yaml|toml)\b")
MAX_QUOTE = 160


def error_line(lines: list[str]) -> tuple[int, str] | None:
    """(line number, text) of the line that best explains a crash, or None.

    The first strong line (a panic comes before its stack trace), else the last weak one
    (the error closest to the exit).
    """
    for number, line in enumerate(lines):
        if _STRONG.search(line) and not line.lower().startswith(("goroutine", "  ", "\t")):
            return number, line.strip()
    for number in range(len(lines) - 1, -1, -1):
        if _WEAK.search(lines[number]):
            return number, lines[number].strip()
    return None


def message(line: str) -> str:
    """A log line without its timestamp and level."""
    return _PREFIX.sub("", line.strip(), count=1).strip() or line.strip()


def quote(line: str) -> str:
    """The message of a log line, shortened."""
    text = message(line)
    return text if len(text) <= MAX_QUOTE else text[: MAX_QUOTE - 1].rstrip() + "…"


def is_config_error(line: str) -> bool:
    return bool(_CONFIG.search(line))


def mounted_configmaps(pod: PodSnapshot, container: ContainerSnapshot) -> list[str]:
    """Names of the ConfigMaps this container mounts as files."""
    mounted = {m.split(":", 1)[0] for m in container.mounts}
    names = []
    for volume in pod.volumes:
        name, _, source = volume.partition(": ")
        if name in mounted and source.startswith("configMap/"):
            names.append(source.removeprefix("configMap/"))
    return names
