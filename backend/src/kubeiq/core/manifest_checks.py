"""Security checks of YAML that is about to be applied, for any product that applies some.

Products do not import each other. Cluster Security brings the check and ``main.py`` hands it over
here, unless it is off; Cluster Manager asks here and knows nothing of the scanners.
"""

from collections.abc import Awaitable, Callable

from pydantic import BaseModel, Field


class CheckError(RuntimeError):
    """The check could not run; the message is for the person who asked."""


class Problem(BaseModel):
    title: str
    severity: str  # critical | high | medium | low
    detail: str = ""
    line: int | None = None


class ManifestCheck(BaseModel):
    added: list[Problem] = Field(default_factory=list)  # not in the YAML it replaces
    present: list[Problem] = Field(default_factory=list)
    compared: bool = False  # there was a YAML to compare with


# The new YAML, and the one it replaces if any.
Checker = Callable[[str, str | None], Awaitable[ManifestCheck]]
_checker: Checker | None = None


def use(checker: Checker | None) -> None:
    global _checker
    _checker = checker


async def run(after: str, before: str | None = None) -> ManifestCheck:
    if _checker is None:
        raise CheckError("No security check is available")
    return await _checker(after, before)
