"""Istio's mutual TLS: which PeerAuthentication applies to a workload, and what it says.

The most specific one with a mode wins: the workload's (it has a selector), then the namespace's,
then the mesh's (in Istio's root namespace, without a selector). ``UNSET`` means "ask the next one
up", and without any the mode is PERMISSIVE: plain text is accepted. Of several at one level Istio
takes the oldest.
"""

from typing import Any

from pydantic import BaseModel, Field

from kubeiq.network.models import Mtls, MtlsState

_MODES: dict[str, MtlsState] = {
    "STRICT": "strict",
    "PERMISSIVE": "permissive",
    "DISABLE": "disabled",
}


class PeerAuthentication(BaseModel):
    name: str
    namespace: str
    created: str = ""
    selector: dict[str, str] = Field(default_factory=dict)
    mode: str = "UNSET"
    ports: dict[str, str] = Field(default_factory=dict)

    @classmethod
    def parse(cls, obj: dict[str, Any]) -> "PeerAuthentication":
        meta, spec = obj["metadata"], obj.get("spec") or {}
        return cls(
            name=meta["name"],
            namespace=meta["namespace"],
            created=str(meta.get("creationTimestamp") or ""),
            selector=(spec.get("selector") or {}).get("matchLabels") or {},
            mode=(spec.get("mtls") or {}).get("mode") or "UNSET",
            ports={
                str(port): (value or {}).get("mode") or "UNSET"
                for port, value in (spec.get("portLevelMtls") or {}).items()
            },
        )

    def matches(self, labels: dict[str, str]) -> bool:
        return all(labels.get(k) == v for k, v in self.selector.items())


def _oldest(found: list[PeerAuthentication]) -> PeerAuthentication | None:
    return min(found, key=lambda p: (p.created, p.name)) if found else None


def effective(
    policies: list[PeerAuthentication], root: str | None, namespace: str, labels: dict[str, str]
) -> Mtls:
    """``root``: the mesh's root namespace, None when it is not known."""
    workload = _oldest(
        [p for p in policies if p.selector and p.namespace == namespace and p.matches(labels)]
    )
    if workload and namespace == root:
        # Istio handles a policy with a selector in the root namespace in its own way.
        return Mtls(state="unknown", note="Set by a policy in Istio's root namespace")
    own = _oldest(
        [p for p in policies if not p.selector and p.namespace == namespace and namespace != root]
    )
    mesh = _oldest([p for p in policies if not p.selector and root and p.namespace == root])
    levels = (("workload", workload), ("namespace", own), ("mesh", mesh))
    state: MtlsState | None = None
    source = "default"
    for name, policy in levels:
        if policy is not None and policy.mode != "UNSET":
            state, source = _MODES.get(policy.mode, "unknown"), name
            break
    if state is None:
        if root is None:
            return Mtls(state="unknown", note="KubeiQ could not tell Istio's root namespace")
        state = "permissive"
    ports = {
        port: _MODES.get(mode, "unknown")
        for port, mode in (workload.ports if workload else {}).items()
        if mode != "UNSET" and _MODES.get(mode) != state
    }
    if not ports:
        return Mtls(state=state, source=source)
    named = ", ".join(f"port {p} is {m}" for p, m in sorted(ports.items()))
    return Mtls(state="partial", source="workload", note=f"{state} except that {named}")
