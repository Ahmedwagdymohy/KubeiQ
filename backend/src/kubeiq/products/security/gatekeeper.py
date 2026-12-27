"""OPA Gatekeeper's violations, when the cluster has it. Gatekeeper audits the objects that exist
against the rules (constraints) its admins wrote and keeps the result in each constraint's status.
KubeiQ reads that; it runs no rule itself.
"""

from typing import Any

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException

from kubeiq.clusters.kube import InvalidPathError, resource_path
from kubeiq.core.k8s import get_json
from kubeiq.products.security.models import Check, Finding, PolicyRule, ScanResult, Severity, Target
from kubeiq.security.redaction import redact

GROUP = "constraints.gatekeeper.sh"
MAX_CONSTRAINTS = 500
MAX_VIOLATIONS = 5000
# Gatekeeper has no severities. What it does about a violation says how much its admins mind.
_SEVERITY: dict[str, Severity] = {"deny": "high", "warn": "medium", "dryrun": "low"}
_FIX = "Change the object so that it meets the policy."
_DOES = {
    "deny": "Gatekeeper refuses new objects like this; this one was there before, or came in while "
    "Gatekeeper was not watching.",
    "warn": "Gatekeeper only warns about it.",
    "dryrun": "Gatekeeper only records it (dry run).",
}


def parse(constraints: list[dict[str, Any]]) -> ScanResult:
    result = ScanResult()
    found: dict[tuple[str, str, str], Finding] = {}
    for obj in constraints:
        kind, meta = obj.get("kind") or "", obj.get("metadata") or {}
        name, status = meta.get("name") or "", obj.get("status") or {}
        if not kind or not name:
            continue
        action = str((obj.get("spec") or {}).get("enforcementAction") or "deny")
        violations = status.get("violations") or []
        total = status.get("totalViolations")
        result.rules.append(
            PolicyRule(
                kind=kind,
                name=name,
                action=action,
                violations=int(total) if total is not None else len(violations),
                listed=len(violations),
                audited_at=status.get("auditTimestamp"),
            )
        )
        for v in violations:
            if not v.get("kind") or not v.get("name"):
                continue
            target = Target(kind=v["kind"], name=v["name"], namespace=v.get("namespace") or None)
            message = redact(str(v.get("message") or ""))[:1000]
            key = (kind, name, target.ref)
            if key in found:  # one per container: one finding that says all
                if message not in found[key].description:
                    found[key].description += f" {message}"
                continue
            if len(found) >= MAX_VIOLATIONS:
                break
            does = str(v.get("enforcementAction") or action)
            found[key] = Finding(
                key=f"gatekeeper:{kind}/{name}:{target.ref}",
                title=f"Breaks the policy {name}",
                severity=_SEVERITY.get(does, "medium"),
                category="policy",
                target=target,
                checks=[Check(tool="gatekeeper", id=f"{kind}/{name}", name=kind)],
                description=message,
                remediation=f"{_FIX} {_DOES.get(does, '')}".strip(),
            )
    result.findings = list(found.values())
    return result


def collect(api: ApiClient) -> tuple[ScanResult, list[str]] | None:
    """What Gatekeeper found and what could not be read, or None when it is not installed."""
    try:
        groups = get_json(api, "/apis").get("groups") or []
        version = next(
            (g["preferredVersion"]["version"] for g in groups if g.get("name") == GROUP), None
        )
        if version is None:
            return None
        resources = get_json(api, f"/apis/{GROUP}/{version}").get("resources") or []
    except ApiException:
        return ScanResult(), ["KubeiQ could not see whether the cluster has Gatekeeper"]
    constraints: list[dict[str, Any]] = []
    refused, failed = 0, 0
    for resource in resources:
        if "/" in resource.get("name", "") or "list" not in (resource.get("verbs") or []):
            continue
        try:
            path = resource_path(GROUP, version, resource["name"])
            page = get_json(api, path, [("limit", str(MAX_CONSTRAINTS))])
        except InvalidPathError:
            continue
        except ApiException as exc:
            refused += exc.status in (401, 403)
            failed += exc.status not in (401, 403, 404)
            continue
        # Lists leave the kind out of their items.
        constraints += [{"kind": resource["kind"], **o} for o in page.get("items") or []]
    notes = []
    if refused:
        notes.append(
            "KubeiQ may not read Gatekeeper's constraints. Update KubeiQ's read-only role to "
            "include them"
        )
    if failed:
        notes.append(f"{failed} kinds of Gatekeeper constraint could not be read")
    result = parse(constraints)
    cut = [r for r in result.rules if r.violations > r.listed]
    if cut:
        notes.append(
            f"Gatekeeper names only the first violations of a policy, so {len(cut)} "
            f"{'policy has' if len(cut) == 1 else 'policies have'} more than are listed here"
        )
    return result, notes
