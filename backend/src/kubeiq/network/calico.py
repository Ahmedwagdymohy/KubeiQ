"""Calico's policies, as far as KubeiQ reads them: which workloads a policy selects and in which
direction. Rules are ordered and tiered, so only plain cases get a verdict; the rest say that a
policy applies, or that its effect is not known.
"""

import re
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, Field

from kubeiq.network.models import Traffic

Labels = dict[str, str]
Match = Callable[[Labels], bool]

_TOKEN = re.compile(
    r"\s*(?:(?P<op>&&|\|\||==|!=|!|\(|\)|\{|\}|,)|(?P<text>\"[^\"]*\"|'[^']*')"
    r"|(?P<word>[A-Za-z0-9_./-]+))"
)
_MAX_SELECTOR = 4096
_MAX_DEPTH = 32


class SelectorError(ValueError):
    pass


class _Parser:
    """Calico's selector language: ``all()``, ``has(k)``, ``k == 'v'``, ``k in {'a'}``,
    ``k contains 'v'``, ``!``, ``&&``, ``||`` and parentheses."""

    def __init__(self, text: str) -> None:
        if len(text) > _MAX_SELECTOR:
            raise SelectorError("too long")
        self.tokens: list[tuple[str, str]] = []
        text = text.rstrip()
        at = 0
        while at < len(text):
            found = _TOKEN.match(text, at)
            if not found or found.lastgroup is None:
                raise SelectorError(text[at : at + 20])
            self.tokens.append((found.lastgroup, found.group(found.lastgroup)))
            at = found.end()
        self.at = 0
        self.depth = 0

    def peek(self) -> tuple[str, str]:
        return self.tokens[self.at] if self.at < len(self.tokens) else ("end", "")

    def next(self) -> tuple[str, str]:
        token = self.peek()
        self.at += 1
        return token

    def expect(self, value: str) -> None:
        if self.next() != ("op", value):
            raise SelectorError(f"expected {value}")

    def parse(self) -> Match:
        match = self.either()
        if self.peek()[0] != "end":
            raise SelectorError(self.peek()[1])
        return match

    def either(self) -> Match:
        parts = [self.both()]
        while self.peek() == ("op", "||"):
            self.next()
            parts.append(self.both())
        return parts[0] if len(parts) == 1 else lambda labels: any(p(labels) for p in parts)

    def both(self) -> Match:
        parts = [self.one()]
        while self.peek() == ("op", "&&"):
            self.next()
            parts.append(self.one())
        return parts[0] if len(parts) == 1 else lambda labels: all(p(labels) for p in parts)

    def one(self) -> Match:
        self.depth += 1
        if self.depth > _MAX_DEPTH:
            raise SelectorError("nested too deep")
        try:
            return self._one()
        finally:
            self.depth -= 1

    def _one(self) -> Match:
        kind, value = self.next()
        if (kind, value) == ("op", "!"):
            inner = self.one()
            return lambda labels: not inner(labels)
        if (kind, value) == ("op", "("):
            inner = self.either()
            self.expect(")")
            return inner
        if kind != "word":
            raise SelectorError(value or "unexpected end")
        if value in ("all", "global") and self.peek() == ("op", "("):
            self.next()
            self.expect(")")
            # global() is about namespaces: the ones that are none. A pod always has one.
            everything = value == "all"
            return lambda _labels: everything
        if value == "has" and self.peek() == ("op", "("):
            self.next()
            key = self.word()
            self.expect(")")
            return lambda labels: key in labels
        return self.comparison(value)

    def comparison(self, key: str) -> Match:
        _, operator = self.next()
        if operator == "not":
            if self.next() != ("word", "in"):
                raise SelectorError("expected in")
            values = self.values()
            return lambda labels: labels.get(key) not in values
        if operator == "in":
            values = self.values()
            return lambda labels: labels.get(key) in values
        if operator in ("starts", "ends"):
            if self.next() != ("word", "with"):
                raise SelectorError("expected with")
            text = self.text()
            if operator == "starts":
                return lambda labels: key in labels and labels[key].startswith(text)
            return lambda labels: key in labels and labels[key].endswith(text)
        if operator not in ("==", "!=", "contains"):
            raise SelectorError(operator or "unexpected end")
        text = self.text()
        if operator == "==":
            return lambda labels: labels.get(key) == text
        if operator == "!=":
            return lambda labels: labels.get(key) != text
        return lambda labels: key in labels and text in labels[key]

    def word(self) -> str:
        kind, value = self.next()
        if kind != "word":
            raise SelectorError(value)
        return value

    def text(self) -> str:
        kind, value = self.next()
        if kind != "text":
            raise SelectorError(value)
        return value[1:-1]

    def values(self) -> set[str]:
        self.expect("{")
        found: set[str] = set()
        while self.peek() != ("op", "}"):
            found.add(self.text())
            if self.peek() == ("op", ","):
                self.next()
            elif self.peek() != ("op", "}"):
                raise SelectorError("expected ,")
        self.next()
        return found


def selector(text: str | None) -> Match:
    """An empty selector selects everything, as in Calico."""
    return _Parser(text).parse() if text and text.strip() else lambda _labels: True


class CalicoPolicy(BaseModel):
    name: str
    namespace: str | None  # None: a GlobalNetworkPolicy
    spec: dict[str, Any] = Field(default_factory=dict)

    @property
    def label(self) -> str:
        """How it is named to people who may see one namespace only: a global policy lies
        outside it."""
        return self.name if self.namespace else "a cluster-wide Calico policy"

    def types(self) -> set[str]:
        """Calico's default when ``types`` is left out."""
        if given := self.spec.get("types"):
            return set(given)
        ingress, egress = bool(self.spec.get("ingress")), bool(self.spec.get("egress"))
        if egress:
            return {"Ingress", "Egress"} if ingress else {"Egress"}
        return {"Ingress"}

    def selects(self, namespace: str, labels: Labels, ns_labels: Labels | None) -> bool | None:
        """None when it cannot be told."""
        if self.namespace is not None and self.namespace != namespace:
            return False
        if self.spec.get("doNotTrack") or self.spec.get("preDNAT"):
            return False  # for the nodes' own interfaces, never for pods
        if "projectcalico.org/serviceaccount" in (self.spec.get("selector") or ""):
            return None  # a label Calico adds from the service account, which KubeiQ does not read
        try:
            if not selector(self.spec.get("selector"))(labels):
                return False
            if self.namespace is None and self.spec.get("namespaceSelector"):
                if ns_labels is None:
                    return None
                if not selector(self.spec["namespaceSelector"])(ns_labels):
                    return False
        except SelectorError:
            return None
        return None if self.spec.get("serviceAccountSelector") else True


def pod_labels(namespace: str, labels: Labels) -> Labels:
    """The labels Calico adds to what it calls a workload endpoint."""
    return {
        **labels,
        "projectcalico.org/namespace": namespace,
        "projectcalico.org/orchestrator": "k8s",
    }


def namespace_labels(namespace: str, labels: Labels) -> Labels:
    return {**labels, "projectcalico.org/name": namespace, "kubernetes.io/metadata.name": namespace}


_ANYONE = {"action"}


def _allows_all(rule: dict[str, Any]) -> bool:
    """An Allow without any condition. Metadata does not narrow it."""
    if rule.get("action") != "Allow":
        return False
    return not any(v for k, v in rule.items() if k not in _ANYONE and k != "metadata")


def verdict(policies: list[CalicoPolicy], direction: str) -> Traffic:
    """What the policies that select a pod amount to in one direction."""
    rules = [r for p in policies for r in p.spec.get(direction.lower()) or []]
    actions = {r.get("action") for r in rules}
    if not rules:
        return "denied"
    if actions - {"Allow", "Deny", "Log"}:  # Pass hands over to the next tier
        return "unknown"
    if any(_allows_all(r) for r in rules):
        # A Deny before it still limits something; without one, everything passes.
        return "limited" if "Deny" in actions else "open"
    return "limited" if "Allow" in actions else "denied"
