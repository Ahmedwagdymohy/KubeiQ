"""What Kubernetes network policies mean for one pod.

Policies only add: a pod that at least one policy selects for a direction is closed in that
direction, except for what any of them allows. A pod none selects is open. A policy without
``policyTypes`` is about ingress, and about egress only when it has egress rules.
"""

from typing import Any

from pydantic import BaseModel, Field

from kubeiq.network.models import Traffic
from kubeiq.relations.models import PodSelector

_ANYWHERE = {"0.0.0.0/0", "::/0"}


class Policy(BaseModel):
    name: str
    namespace: str
    selector: PodSelector
    types: set[str]
    ingress: list[dict[str, Any]] = Field(default_factory=list)
    egress: list[dict[str, Any]] = Field(default_factory=list)

    @classmethod
    def parse(cls, obj: dict[str, Any]) -> "Policy":
        spec = obj.get("spec") or {}
        egress = spec.get("egress") or []
        types = spec.get("policyTypes") or ["Ingress", *(["Egress"] if egress else [])]
        return cls(
            name=obj["metadata"]["name"],
            namespace=obj["metadata"]["namespace"],
            selector=PodSelector.parse(spec.get("podSelector")),
            types=set(types),
            ingress=[r or {} for r in spec.get("ingress") or []],
            egress=[r or {} for r in egress],
        )

    def selects(self, namespace: str, labels: dict[str, str]) -> bool:
        return self.namespace == namespace and self.selector.matches(labels)


def _allows_all(rule: dict[str, Any], peers: str) -> bool:
    """A rule with neither peers nor ports allows everything; so does one for every address."""
    if rule.get("ports"):
        return False
    given = rule.get(peers)
    if not given:
        return True
    blocks = [p.get("ipBlock") or {} for p in given]
    return any(b.get("cidr") in _ANYWHERE and not b.get("except") for b in blocks)


def verdict(policies: list[Policy], direction: str) -> Traffic:
    """``policies``: those that select the pod for this direction."""
    if not policies:
        return "none"
    peers = "from" if direction == "Ingress" else "to"
    rules = [r for p in policies for r in getattr(p, direction.lower())]
    if any(_allows_all(r, peers) for r in rules):
        return "open"
    return "limited" if rules else "denied"
