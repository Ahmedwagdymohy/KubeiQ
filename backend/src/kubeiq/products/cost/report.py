"""Turn a priced cluster into the breakdown a reader may see."""

from collections.abc import Iterable
from datetime import UTC, datetime

from kubeiq.products.cost.allocate import Priced
from kubeiq.products.cost.models import Group, NodeRow, Report, Row, RowBasis
from kubeiq.products.cost.prices import HOURS_PER_MONTH

NO_LABEL = "(not set)"
MONTH = HOURS_PER_MONTH


class _Sum:
    def __init__(self, key: str, name: str, namespace: str | None, kind: str | None) -> None:
        self.row = Row(key=key, name=name, namespace=namespace, kind=kind, monthly=0)
        self.bases: set[RowBasis] = set()
        self.measured = False

    def basis(self) -> RowBasis:
        if len(self.bases) > 1:
            return "mixed"
        return next(iter(self.bases), "generic")


def _monthly(rows: Iterable[Row]) -> float:
    return sum(r.monthly for r in rows)


def build(
    cluster_id: str,
    priced: Priced,
    group: Group,
    prices_updated: str,
    namespaces: set[str] | None = None,
    label: str | None = None,
    storage_basis: RowBasis = "generic",
) -> Report:
    """``namespaces``: the ones the reader may see; None means the whole cluster."""
    whole = namespaces is None
    sums: dict[str, _Sum] = {}

    def visible(namespace: str) -> bool:
        return namespaces is None or namespace in namespaces

    def at(key: str, name: str, namespace: str | None, kind: str | None) -> _Sum:
        if key not in sums:
            sums[key] = _Sum(key, name, namespace, kind)
        return sums[key]

    def by_label(labels: dict[str, str]) -> _Sum:
        value = labels.get(label or "", NO_LABEL)
        return at(value, value, None, None)

    for pod in priced.pods:
        if not visible(pod.namespace) or not pod.node:
            continue  # a pod that waits for a node holds nothing and costs nothing
        if group == "namespace":
            found = at(pod.namespace, pod.namespace, pod.namespace, None)
        elif group == "workload":
            w = pod.workload
            found = at(w.key, w.name, w.namespace, w.kind)
        elif group == "node":
            found = at(pod.node, pod.node, None, None)
        else:
            found = by_label(pod.labels)
        row = found.row
        row.cpu_monthly += pod.cpu_cost * MONTH
        row.memory_monthly += pod.memory_cost * MONTH
        row.gpu_monthly += pod.gpu_cost * MONTH
        row.cpu_request += pod.cpu_request
        row.memory_request += pod.memory_request
        if pod.cpu_usage is not None:
            row.cpu_usage = (row.cpu_usage or 0) + pod.cpu_usage
            row.memory_usage = (row.memory_usage or 0) + (pod.memory_usage or 0)
        row.pods += 1
        found.bases.add(pod.basis)

    if group != "node":
        for claim in priced.claims:
            if not visible(claim.namespace):
                continue
            if group == "namespace":
                found = at(claim.namespace, claim.namespace, claim.namespace, None)
            elif group == "workload":
                owner = claim.mounted_by[0] if claim.mounted_by else None
                found = (
                    at(owner.key, owner.name, owner.namespace, owner.kind)
                    if owner
                    else at(
                        f"{claim.namespace}/PersistentVolumeClaim/{claim.name}",
                        claim.name,
                        claim.namespace,
                        "PersistentVolumeClaim",
                    )
                )
            else:
                found = by_label(claim.labels)
            found.row.storage_monthly += claim.cost * MONTH
            found.bases.add(storage_basis)
        for lb in priced.balancers:
            if not visible(lb.namespace):
                continue
            if group == "namespace":
                found = at(lb.namespace, lb.namespace, lb.namespace, None)
            elif group == "workload":
                key = f"{lb.namespace}/Service/{lb.name}"
                found = at(key, lb.name, lb.namespace, "Service")
            else:
                found = by_label(lb.labels)
            found.row.network_monthly += lb.cost * MONTH
            found.bases.add(storage_basis)

    rows = []
    for found in sums.values():
        r = found.row
        r.monthly = (
            r.cpu_monthly + r.memory_monthly + r.gpu_monthly + r.storage_monthly + r.network_monthly
        )
        r.basis = found.basis()
        rows.append(r)
    rows.sort(key=lambda r: (-r.monthly, r.key))

    money: dict[str, float] = {}
    for found in sums.values():
        for basis in found.bases:
            money[basis] = money.get(basis, 0) + found.row.monthly / len(found.bases)
    report = Report(
        cluster_id=cluster_id,
        at=datetime.now(UTC),
        currency=priced.currency,
        group=group,
        label=label if group == "label" else None,
        whole=whole,
        monthly=_monthly(rows),
        storage_monthly=sum(r.storage_monthly for r in rows),
        network_monthly=sum(r.network_monthly for r in rows),
        metrics=priced.metrics,
        gaps=dict(priced.snapshot.gaps),
        rows=rows,
        prices_updated=prices_updated,
    )
    if whole:
        compute, idle = priced.compute * MONTH, priced.idle * MONTH
        report.compute_monthly = compute
        report.idle_monthly = idle
        report.idle_share = idle / compute if compute else None
        report.storage_monthly = priced.storage * MONTH
        report.network_monthly = priced.network * MONTH
        report.monthly = priced.total * MONTH
        report.nodes = sorted(
            (
                NodeRow(
                    name=n.name,
                    instance=n.rates.instance,
                    region=n.rates.region,
                    provider=n.rates.provider,
                    spot=n.rates.spot,
                    basis=n.rates.basis,
                    cores=n.cores,
                    memory=n.memory,
                    gpus=n.gpus,
                    monthly=n.rates.hourly * MONTH,
                    idle_monthly=n.idle * MONTH,
                    pods=n.pods,
                    cpu_requested=n.cpu_requested,
                    memory_requested=n.memory_requested,
                )
                for n in priced.nodes
            ),
            key=lambda n: (-n.monthly, n.name),
        )
        money = {}
        for n in priced.nodes:
            money[n.rates.basis] = money.get(n.rates.basis, 0) + n.rates.hourly * MONTH
        other = (priced.storage + priced.network) * MONTH
        if other:
            money[storage_basis] = money.get(storage_basis, 0) + other
    total = sum(money.values())
    report.accuracy = {k: round(v / total, 4) for k, v in money.items()} if total else {}
    report.notes = _notes(priced, report)
    return report


def _notes(priced: Priced, report: Report) -> list[str]:
    notes = []
    if not priced.metrics:
        notes.append(
            "Usage is not measured on this cluster (no metrics-server), so every workload is "
            "priced by what it requests"
        )
    unrequested = sum(
        1 for p in priced.pods if p.node and p.cpu_request == 0 and p.memory_request == 0
    )
    if unrequested:
        notes.append(
            f"{unrequested} pods request no CPU or memory. They are priced by what they use"
            if priced.metrics
            else f"{unrequested} pods request no CPU or memory, so they show as free"
        )
    if any(n.rates.spot for n in priced.nodes):
        notes.append("Spot nodes are priced at the list price less the spot discount in Prices")
    return notes
