# Copyright 2025 The Kubernetes Authors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Modified by the KubeiQ Authors: ported from Headlamp's
# frontend/src/components/resourceMap/sources/definitions/relations.tsx to Python, running on
# KubeiQ's collected snapshots instead of live KubeObjects. Owner links use the controller name
# (same namespace) instead of UIDs, and Secret relations use names from pod references only. Pods
# are found through label and name indexes instead of comparing every pair, routes and gateways
# match across namespaces, and claims, gateways and network policies can be shared by groups.
"""Relations between resources: which edges the map draws, and what a change would affect.

Edge direction follows Headlamp: a pod points at its owner, a Service at the pods it selects,
an Ingress or a route at its Services, a PVC at the pods that mount it, an HPA at what it scales,
a NetworkPolicy and a PodDisruptionBudget at the pods they select.
"""

import re
from collections import defaultdict
from collections.abc import Iterable
from typing import Literal

from kubeiq.relations.models import Edge, Resource

ROUTES = {"HTTPRoute", "GRPCRoute"}
# Kinds that name what they point at in ``refs``.
_BY_NAME = {"Ingress", "HorizontalPodAutoscaler", "Gateway", *ROUTES}


def matches_labels(selector: dict[str, str], labels: dict[str, str]) -> bool:
    return bool(selector) and all(labels.get(k) == v for k, v in selector.items())


def _edge(
    source: Resource, target: Resource, shared: Literal["source", "target"] | None = None
) -> Edge:
    return Edge(
        id=f"{source.ref}->{target.ref}",
        source=source.ref,
        target=target.ref,
        shared=shared,
    )


class _Pods:
    """Pods by namespace and by label, so a selector looks at few of them."""

    def __init__(self, pods: list[Resource]) -> None:
        self._namespace: dict[str | None, list[Resource]] = defaultdict(list)
        self._label: dict[tuple[str | None, str, str], list[Resource]] = defaultdict(list)
        for p in pods:
            self._namespace[p.namespace].append(p)
            for key, value in p.labels.items():
                self._label[(p.namespace, key, value)].append(p)

    def having(self, namespace: str | None, labels: dict[str, str]) -> list[Resource]:
        """Pods with all these labels: every pod of the namespace when there are none."""
        if not labels:
            return self._namespace.get(namespace, [])
        few = min((self._label.get((namespace, k, v), []) for k, v in labels.items()), key=len)
        return [p for p in few if matches_labels(labels, p.labels)]


def _claim_of(claim: str, stateful_set: Resource) -> bool:
    """A StatefulSet's claims are named <template>-<set>-<ordinal>."""
    return any(
        re.fullmatch(rf"{re.escape(f'{template}-{stateful_set.name}')}-\d+", claim)
        for template in stateful_set.claim_templates
    )


def build_edges(resources: Iterable[Resource]) -> list[Edge]:
    items = list(resources)
    by_ref = {r.ref: r for r in items}

    def find(kind: str, namespace: str | None, name: str) -> Resource | None:
        if "/" in name:
            namespace, name = name.split("/", 1)
        return by_ref.get("/".join(p for p in (kind, namespace, name) if p))

    edges: list[Edge] = []
    pods = _Pods([r for r in items if r.kind == "Pod"])
    mounted: set[str] = set()
    for r in items:
        # Owner relations: Pod -> ReplicaSet/StatefulSet/DaemonSet/Job, ReplicaSet -> Deployment,
        # Job -> CronJob.
        if r.owner:
            kind, _, name = r.owner.partition("/")
            owner = find(kind, r.namespace, name)
            if owner:
                edges.append(_edge(r, owner))

        # Service -> Pod by label selector.
        if r.kind == "Service" and r.selector:
            edges.extend(_edge(r, p) for p in pods.having(r.namespace, r.selector))

        # NetworkPolicy, PodDisruptionBudget -> Pod. One policy often covers a whole namespace; it
        # must not merge all its apps into one group.
        if r.pod_selector is not None:
            edges.extend(
                _edge(r, p, "source")
                for p in pods.having(r.namespace, r.pod_selector.labels)
                if r.pod_selector.matches(p.labels)
            )

        # Ingress -> Service, Ingress -> TLS Secret; HPA -> scale target; route -> Service and
        # Gateway. A Gateway serves many apps, so it does not merge them either.
        if r.kind in _BY_NAME:
            for kind, names in r.refs.items():
                for name in names:
                    target = find(kind, r.namespace, name)
                    if target:
                        edges.append(_edge(r, target, "target" if kind == "Gateway" else None))

        if r.kind == "Pod":
            # Pod -> ConfigMap / Secret (volumes, envFrom, env refs).
            for kind in ("ConfigMap", "Secret"):
                for name in r.refs.get(kind, []):
                    target = find(kind, r.namespace, name)
                    if target:
                        edges.append(_edge(r, target))
            # PVC -> Pod. A ReadWriteMany claim can be mounted by unrelated pods; it must not
            # merge their groups into one (Headlamp #4310), so the PVC side is marked shared.
            for name in r.refs.get("PersistentVolumeClaim", []):
                claim = find("PersistentVolumeClaim", r.namespace, name)
                if claim:
                    mounted.add(claim.ref)
                    rwx = "ReadWriteMany" in claim.access_modes
                    edges.append(_edge(claim, r, "source" if rwx else None))

    # PVC -> StatefulSet, for the claims no pod mounts now (kept after a scale down). The others
    # already reach the set through their pod.
    sets: dict[str | None, list[Resource]] = defaultdict(list)
    for r in items:
        if r.kind == "StatefulSet" and r.claim_templates:
            sets[r.namespace].append(r)
    for r in items:
        if r.kind == "PersistentVolumeClaim" and r.ref not in mounted:
            edges.extend(_edge(r, s) for s in sets.get(r.namespace, []) if _claim_of(r.name, s))

    unique: dict[str, Edge] = {}
    for edge in edges:
        unique.setdefault(edge.id, edge)
    return list(unique.values())


def pointing_at(edges: Iterable[Edge], refs: Iterable[str], kinds: set[str]) -> list[str]:
    """Refs of the objects of some kinds that point straight at any of ``refs``, in edge order."""
    targets = set(refs)
    found = (e.source for e in edges if e.target in targets)
    return list(dict.fromkeys(s for s in found if s.split("/", 1)[0] in kinds))
