"""Fixes that close many results at once (ADR 0057), ranked by what they close.

Two kinds, both worked out from the scan without a model:

- an image: every vulnerability in it that has a fix goes with one rebuild or one newer tag, so
  "update this image" is one thing to do however many CVEs it closes;
- a setting: the same field on many workloads (``runAsNonRoot``) is one change repeated, usually
  in one chart or one template.

Accepted results and Kubernetes' own objects are left out: the list is what a team can act on.
"""

from collections import Counter, defaultdict
from collections.abc import Iterable
from typing import Literal

from pydantic import BaseModel, Field

from kubeiq.products.security import merge
from kubeiq.products.security.models import (
    SEVERITIES,
    WEIGHT,
    Finding,
    Severity,
    Target,
    Vulnerability,
)

SHOWN_TARGETS = 20
SHOWN_PACKAGES = 5
MOST = 50


class PackageFix(BaseModel):
    package: str
    installed: str
    fixed: str
    closes: int


class FixGroup(BaseModel):
    key: str
    kind: Literal["image", "setting"]
    title: str
    closes: int  # results that go away with it
    severities: dict[Severity, int]
    severity: Severity  # the worst it closes
    score: int
    targets: list[Target] = Field(default_factory=list)  # the first ones
    targets_total: int = 0
    remediation: str = ""
    image: str | None = None
    packages: list[PackageFix] = Field(default_factory=list)  # the ones that close the most
    finding: str | None = None  # the key of its first finding, to open it

    def said(self) -> str:
        """One line for a message."""
        counts = ", ".join(
            f"{self.severities[s]} {s}" for s in SEVERITIES[:2] if self.severities.get(s)
        )
        counts = f" ({counts})" if counts else ""
        if self.kind == "image":
            what = "vulnerability" if self.closes == 1 else "vulnerabilities"
            return f"{self.title}: closes {self.closes} {what} with a fix{counts}"
        if self.closes == 1:
            target = self.targets[0]
            where = f" in {target.namespace}" if target.namespace else ""
            return f"{self.title}: {target.kind} {target.name}{where}"
        return f"{self.title}: on {self.closes} objects{counts}"


def _worst(severities: dict[Severity, int]) -> Severity:
    return next((s for s in SEVERITIES if severities.get(s)), "low")


def _order(group: FixGroup) -> tuple[int, int, int, str]:
    return (
        -group.severities.get("critical", 0),
        -group.severities.get("high", 0),
        -group.score,
        group.key,
    )


def images(vulnerabilities: Iterable[Vulnerability]) -> list[FixGroup]:
    by_image: dict[str, list[Vulnerability]] = defaultdict(list)
    for v in vulnerabilities:
        if v.fixed and v.accepted is None:
            by_image[merge.image_name(v.image)].append(v)
    groups: list[FixGroup] = []
    for image, found in by_image.items():
        targets: list[Target] = []
        for v in found:
            targets += [w for w in v.workloads if w not in targets]
        if targets and all(merge.system_owned(t) for t in targets):
            continue
        severities = Counter(v.severity for v in found)
        packages: dict[str, list[Vulnerability]] = defaultdict(list)
        for v in found:
            packages[v.package].append(v)
        top = sorted(packages.items(), key=lambda p: (-len(p[1]), p[0]))[:SHOWN_PACKAGES]
        groups.append(
            FixGroup(
                key=f"image:{image}",
                kind="image",
                title=f"Update the image {image}",
                closes=len(found),
                severities={s: severities.get(s, 0) for s in SEVERITIES},
                severity=_worst(dict(severities)),
                score=sum(WEIGHT[v.severity] * 10 for v in found),
                targets=targets[:SHOWN_TARGETS],
                targets_total=len(targets),
                remediation="Rebuild the image on a newer base, or move to a tag that has the "
                "fixed packages. Then roll out the workloads that run it.",
                image=found[0].image,
                packages=[
                    PackageFix(
                        package=name,
                        installed=vs[0].installed,
                        fixed=vs[0].fixed or "",
                        closes=len(vs),
                    )
                    for name, vs in top
                ],
            )
        )
    return groups


def settings(findings: Iterable[Finding]) -> list[FixGroup]:
    same: dict[str, list[Finding]] = defaultdict(list)
    for f in findings:
        if f.accepted is not None or merge.system_owned(f.target):
            continue
        fields = sorted(merge._fields(f))
        lead = f.checks[0] if f.checks else None
        # The same field on many objects is one change; without a field, the same check.
        key = "+".join(fields) if fields else (f"{lead.tool}:{lead.id}" if lead else f.title)
        same[f"{f.category}:{key}"].append(f)
    groups: list[FixGroup] = []
    for key, found in same.items():
        found.sort(key=lambda f: -f.risk)
        severities = Counter(f.severity for f in found)
        groups.append(
            FixGroup(
                key=f"setting:{key}",
                kind="setting",
                title=found[0].title,
                closes=len(found),
                severities={s: severities.get(s, 0) for s in SEVERITIES},
                severity=_worst(dict(severities)),
                score=sum(f.risk for f in found),
                targets=[f.target for f in found[:SHOWN_TARGETS]],
                targets_total=len(found),
                remediation="" if found[0].from_cluster else found[0].remediation,
                finding=found[0].key,
            )
        )
    return groups


def build(findings: Iterable[Finding], vulnerabilities: Iterable[Vulnerability]) -> list[FixGroup]:
    """The fixes worth the most first: what closes the most critical results, then high ones."""
    return sorted(images(vulnerabilities) + settings(findings), key=_order)[:MOST]
