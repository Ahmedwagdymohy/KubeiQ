"""An object reduced to what its relations need, and the relation itself."""

from typing import Any, Literal

from pydantic import BaseModel, Field

Status = Literal["healthy", "warning", "error"]


class Requirement(BaseModel):
    key: str
    operator: str  # In, NotIn, Exists, DoesNotExist
    values: list[str] = Field(default_factory=list)

    def matches(self, labels: dict[str, str]) -> bool:
        match self.operator:
            case "In":
                return labels.get(self.key) in self.values
            case "NotIn":
                return labels.get(self.key) not in self.values
            case "Exists":
                return self.key in labels
            case "DoesNotExist":
                return self.key not in labels
        return False


class PodSelector(BaseModel):
    """A Kubernetes LabelSelector, as disruption budgets and network policies use it: an empty
    one selects every pod of the namespace (a Service's empty selector selects none)."""

    labels: dict[str, str] = Field(default_factory=dict)
    expressions: list[Requirement] = Field(default_factory=list)

    @classmethod
    def of(cls, selector: Any) -> "PodSelector | None":
        """From the client's V1LabelSelector; None (no selector) selects nothing."""
        if selector is None:
            return None
        return cls(
            labels=selector.match_labels or {},
            expressions=[
                Requirement(key=e.key, operator=e.operator, values=e.values or [])
                for e in selector.match_expressions or []
            ],
        )

    @classmethod
    def parse(cls, selector: dict[str, Any] | None) -> "PodSelector":
        """From the API's JSON. A selector that is left out selects every pod, like an empty one."""
        selector = selector or {}
        return cls(
            labels=selector.get("matchLabels") or {},
            expressions=[
                Requirement(key=e["key"], operator=e["operator"], values=e.get("values") or [])
                for e in selector.get("matchExpressions") or []
            ],
        )

    @property
    def everything(self) -> bool:
        return not self.labels and not self.expressions

    def matches(self, labels: dict[str, str]) -> bool:
        return all(labels.get(k) == v for k, v in self.labels.items()) and all(
            e.matches(labels) for e in self.expressions
        )


class Resource(BaseModel):
    """A Kubernetes object reduced to its relations. Built from collectors, never Secrets."""

    kind: str
    name: str
    namespace: str | None = None
    owner: str | None = None  # controller as "Kind/name"
    labels: dict[str, str] = Field(default_factory=dict)
    selector: dict[str, str] = Field(default_factory=dict)  # Service and workload selectors
    pod_selector: PodSelector | None = None  # NetworkPolicy and PodDisruptionBudget
    # kind -> names it points at, in its own namespace unless written "namespace/name"
    refs: dict[str, list[str]] = Field(default_factory=dict)
    claim_templates: list[str] = Field(default_factory=list)  # StatefulSets
    facts: dict[str, str] = Field(default_factory=dict)  # short key facts to show
    access_modes: list[str] = Field(default_factory=list)  # PVCs
    status: Status = "healthy"
    reason: str | None = None

    @property
    def ref(self) -> str:
        return "/".join(p for p in (self.kind, self.namespace, self.name) if p)


class Edge(BaseModel):
    id: str
    source: str
    target: str
    # Which endpoint may be shared without merging the groups it touches (a ReadWriteMany PVC, a
    # Gateway, a network policy). See Headlamp #4310.
    shared: Literal["source", "target"] | None = None
