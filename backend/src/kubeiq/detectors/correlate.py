"""Group findings into incidents and pick the root cause of each.

One bad deploy can produce many findings: 5 crashing pods, a stuck rollout and a Service
with no endpoints. They share a workload, so they become one incident whose root is the
most specific, most certain cause; everything else is listed as related impact.
"""

from collections import defaultdict

from kubeiq.detectors.models import Certainty, Finding, Incident, Severity

_SEVERITY_RANK = {Severity.CRITICAL: 2, Severity.WARNING: 1, Severity.INFO: 0}


def from_pack(f: Finding) -> bool:
    """Found by a rule of a detector pack (``detectors/packs.py``), not by KubeiQ's own rules."""
    return f.detector.startswith("pack:")


def _root_rank(f: Finding) -> tuple[int, int, int, int]:
    return (
        0 if f.symptom else 1,
        int(f.certainty),
        1 if f.cause else 0,
        _SEVERITY_RANK[f.severity],
    )


def correlate(findings: list[Finding]) -> list[Incident]:
    groups: dict[str, list[Finding]] = defaultdict(list)
    for finding in findings:
        groups[finding.workload or finding.resource].append(finding)

    incidents = []
    for workload, group in groups.items():
        # A pack may add what KubeiQ does not see. It never speaks over KubeiQ: where a built-in
        # rule found anything on the workload, every pack finding stays behind it, as related,
        # whatever its type and however sure it says it is.
        own = any(not from_pack(f) for f in group)
        ranked = sorted(
            group,
            key=lambda f: (not (own and from_pack(f)), *_root_rank(f)),
            reverse=True,
        )
        root = _merge_same_cause(ranked)
        # Same cause on other pods counts as occurrences of the root, not as extra impact.
        related = [f for f in ranked if f.id != root.id and not _same_cause(f, root)]
        affected = sorted({f.resource for f in group})
        severity = max((f.severity for f in group), key=_SEVERITY_RANK.__getitem__)
        incidents.append(
            Incident(
                id=workload,
                title=_title(workload, root),
                workload=workload,
                severity=severity,
                root=root,
                related=related,
                affected=affected,
            )
        )
    return sorted(
        incidents,
        key=lambda i: (_SEVERITY_RANK[i.severity], len(i.affected), int(i.root.certainty)),
        reverse=True,
    )


def _same_cause(f: Finding, root: Finding) -> bool:
    """The root's cause seen again, by the same kind of rule: a pack's finding is never counted
    as one more occurrence of a built-in one, or the other way round."""
    return f.type == root.type and f.cause == root.cause and from_pack(f) == from_pack(root)


def _merge_same_cause(ranked: list[Finding]) -> Finding:
    """Pick the root; if several pods share the same root cause, note how many."""
    root = ranked[0].model_copy(deep=True)
    same = [f for f in ranked if _same_cause(f, root)]
    if len(same) > 1:
        root.details["occurrences"] = len(same)
        root.evidence = sorted({ref for f in same for ref in f.evidence})
    return root


def _title(workload: str, root: Finding) -> str:
    name = workload.split("/")[-1]
    return f"{name}: {root.type}" if root.certainty > Certainty.NONE else f"{name}: {root.summary}"
