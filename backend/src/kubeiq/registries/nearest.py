"""The existing tag closest to one that does not exist. Pure functions, no network.

Closest means: the same flavour of the image (``-alpine`` stays ``-alpine``, a release never
becomes a release candidate), then the same major version, minor and patch. A different major
version is reported as such and never as the answer.
"""

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_VERSION = re.compile(r"(v?)(\d{1,9}(?:\.\d{1,9}){0,3})((?!\.?\d).*)")
_COMMIT = re.compile(r"(?=[a-f]*\d)[0-9a-f]{7,64}")
_ALIKE = 0.8


@dataclass(frozen=True)
class Nearest:
    tag: str
    compatible: bool  # False: another major version, or another 0.x one


@dataclass(frozen=True)
class _Version:
    tag: str
    prefix: str
    numbers: tuple[int, ...]
    suffix: str

    @property
    def flavour(self) -> tuple[str, ...]:
        """``-alpine3.20`` and ``-alpine`` are one flavour, ``-rc1`` and no suffix are two."""
        return tuple(re.findall(r"[a-z]+", self.suffix.lower()))

    def part(self, index: int) -> int:
        return self.numbers[index] if index < len(self.numbers) else 0

    @property
    def line(self) -> tuple[int, ...]:
        """Versions meant to be compatible with each other: 1.x, but 0.4.x (semver)."""
        major = self.part(0)
        return (major,) if major else (0, self.part(1))


def _parse(tag: str) -> _Version | None:
    match = _VERSION.fullmatch(tag)
    if match is None:
        return None
    numbers = tuple(int(n) for n in match[2].split("."))
    if len(numbers) == 1 and numbers[0] > 9999:
        return None  # a date or a build number: the one next to it says nothing
    return _Version(tag, match[1], numbers, match[3])


def _distance(want: _Version, have: _Version) -> tuple[object, ...]:
    """Smaller is closer. Where the versions already differ, or where the wanted tag says
    nothing (``1.25``), a higher number is better."""
    gaps: list[int] = []
    same = True
    for i in range(4):
        if same and i < len(want.numbers):
            gap = abs(have.part(i) - want.part(i))
            gaps.append(gap)
            same = gap == 0
        else:
            gaps.append(-have.part(i))
    ours, theirs = (re.findall(r"\d+", v.suffix) for v in (want, have))
    return (
        *gaps[:2],
        have.suffix != want.suffix,
        len(have.numbers) != len(want.numbers),
        *gaps[2:],
        have.numbers < want.numbers,  # as close either way: the newer one
        have.prefix != want.prefix,
        [abs(int(a) - int(b)) for a, b in zip(ours, theirs, strict=False)],
        have.tag,
    )


def _misspelt(wanted: str, tags: list[str]) -> str | None:
    """``lates`` for ``latest``, ``1.25-alpne`` for ``1.25-alpine``. Numbers must match."""
    if any(_COMMIT.fullmatch(part) for part in re.split(r"[-_.]", wanted)):
        return None  # a commit one letter away is another commit
    digits = re.findall(r"\d+", wanted)
    best, score = None, _ALIKE
    for tag in sorted(tags):
        if tag[0] != wanted[0] or abs(len(tag) - len(wanted)) > 1:
            continue
        if re.findall(r"\d+", tag) != digits:
            continue
        ratio = SequenceMatcher(None, wanted, tag).ratio()
        if ratio > score:
            best, score = tag, ratio
    return best


def nearest(wanted: str, tags: list[str]) -> Nearest | None:
    """None when nothing is close enough to be worth saying, or when ``wanted`` is in ``tags``."""
    if not wanted or wanted in tags:
        return None
    want = _parse(wanted)
    if want is not None:
        versions = [v for t in tags if (v := _parse(t)) and v.flavour == want.flavour]
        if versions:
            found = min(versions, key=lambda v: (v.line != want.line, _distance(want, v)))
            return Nearest(found.tag, found.line == want.line)
    spelt = _misspelt(wanted, tags)
    return Nearest(spelt, True) if spelt else None
