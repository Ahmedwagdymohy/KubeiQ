"""The list of releases and one release's page, from records and from objects."""

from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime

from kubernetes.client import ApiClient

from kubeiq.products.manager.helm import advice, reading
from kubeiq.products.manager.helm.models import (
    Readable,
    Release,
    ReleaseDetail,
    ReleaseList,
    ReleaseObject,
    Revision,
)
from kubeiq.products.manager.helm.reading import Key, KindRef, Owned, Record, Records

MAX_NAMESPACES = 40  # read one by one, for people whose projects allow only some
MAX_HISTORY = 50
MAX_SHOWN = 300


def _when(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _readable(records: Records) -> Readable:
    """Secrets decide, because that is where Helm keeps records unless someone changed it."""
    outcomes = set(records.secrets)
    if outcomes <= {"read"}:
        return "read"
    if "read" in outcomes:
        return "partly"
    return "refused" if "refused" in outcomes else "failed"


def _histories(records: Iterable[Record]) -> dict[Key, list[Record]]:
    """Revisions per release, newest first. A release moved from ConfigMaps to Secrets has records
    in both: the storage that changed last is the one in use."""
    stored: dict[tuple[Key, str], list[Record]] = defaultdict(list)
    for record in records:
        stored[(record.key, record.storage)].append(record)
    old = datetime.min.replace(tzinfo=UTC)
    found: dict[Key, list[Record]] = {}
    for (key, _), items in stored.items():
        items.sort(key=lambda r: r.revision, reverse=True)
        if key not in found or (items[0].changed or old) > (found[key][0].changed or old):
            found[key] = items
    return found


def _summary(key: Key, history: list[Record], owned: list[Owned]) -> Release:
    known = Release(namespace=key[0], name=key[1], source="objects", charts=reading.charts(owned))
    if not history:
        return known
    last = history[0]
    return known.model_copy(
        update={
            "source": "record",
            "storage": last.storage,
            "status": last.status,
            "revision": last.revision,
            "revisions": len(history),
            "changed": _when(last.changed),
            "advice": advice.advise(history, datetime.now(UTC)),
        }
    )


def releases(api: ApiClient, namespaces: list[str] | None) -> ReleaseList:
    """Every release in these namespaces; None is the whole cluster. A release lives in the
    namespace of its records, and only those count, wherever its objects are."""
    cut = []
    if namespaces is not None and len(namespaces) > MAX_NAMESPACES:
        cut.append(f"Only the first {MAX_NAMESPACES} of {len(namespaces)} namespaces were read")
        namespaces = namespaces[:MAX_NAMESPACES]
    records = reading.records(api, namespaces)
    scopes = namespaces if namespaces is not None else [None]
    seen = reading.objects(api, [(kind, ns) for kind in reading.LISTED for ns in scopes])
    if records.cut:
        cut.append("This cluster has more Helm records than KubeiQ reads, so releases are missing")
    if seen.cut:
        cut.append(f"Only some objects were read ({', '.join(seen.cut)}), so charts can be missing")

    histories = _histories(records.found)
    owned: dict[Key, list[Owned]] = defaultdict(list)
    for item in seen.found:
        if namespaces is None or item.release[0] in namespaces:
            owned[item.release].append(item)
    found = [
        _summary(key, histories.get(key, []), owned.get(key, [])) for key in {*histories, *owned}
    ]
    found.sort(key=lambda r: (not (r.advice and r.advice.tone == "critical"), r.namespace, r.name))
    return ReleaseList(
        releases=found, records=_readable(records), unchecked=seen.unchecked, cut=cut
    )


def release(
    api: ApiClient, namespace: str, name: str, namespaces: list[str] | None
) -> ReleaseDetail | None:
    """One release, or None when nothing in the cluster mentions it. Its objects are looked for in
    ``namespaces``, the ones the reader may see; None is everywhere."""
    if not reading.RELEASE_NAME.fullmatch(name):
        return None
    key = (namespace, name)
    records = reading.records(api, [namespace], name)
    # The label selector is all the server checks; the record's own name decides.
    history = _histories(r for r in records.found if r.key == key).get(key, [])

    namespaced = [k for k in reading.OBJECTS if k.namespaced]
    seen = reading.objects(api, [(kind, namespace) for kind in namespaced])
    cut = []
    if namespaces is None:
        beyond = reading.objects(api, [(kind, None) for kind in reading.OBJECTS])
    else:
        others = [n for n in namespaces if n != namespace]
        if len(others) > MAX_NAMESPACES:
            cut.append(f"Objects were looked for in {MAX_NAMESPACES} of your namespaces only")
        jobs: list[tuple[KindRef, str | None]] = [
            (kind, n) for kind in namespaced for n in others[:MAX_NAMESPACES]
        ]
        beyond = reading.objects(api, jobs)
    if partly := sorted({*seen.cut, *beyond.cut}):
        cut.append(f"Only some objects were read ({', '.join(partly)}), so some can be missing")
    if records.cut:
        cut.append(f"Only the first {reading.MAX_RECORDS} revisions were read")

    order = [k.kind for k in reading.OBJECTS]
    mine = {
        (o.kind.kind, o.namespace, o.name): o
        for o in [*seen.found, *beyond.found]
        if o.release == key
    }
    owned = sorted(
        mine.values(), key=lambda o: (order.index(o.kind.kind), o.namespace or "", o.name)
    )
    if not history and not owned:
        return None

    unchecked = list(seen.unchecked)
    wide = {k.kind for k in reading.OBJECTS if not k.namespaced}
    unchecked += [k for k in beyond.unchecked if k in wide]
    elsewhere = [k for k in beyond.unchecked if k not in wide and k not in unchecked]
    if len(elsewhere) + len(seen.unchecked) >= len(namespaced):
        unchecked.append("other namespaces")
    else:
        unchecked += [f"{k} in other namespaces" for k in elsewhere]
    return ReleaseDetail(
        **_summary(key, history, owned).model_dump(),
        records=_readable(records),
        history=[_revision(r, last=i == 0) for i, r in enumerate(history[:MAX_HISTORY])],
        more_revisions=max(0, len(history) - MAX_HISTORY),
        objects=[
            ReleaseObject(
                group=o.kind.group,
                version=o.kind.version,
                resource=o.kind.resource,
                kind=o.kind.kind,
                namespace=o.namespace,
                name=o.name,
            )
            for o in owned[:MAX_SHOWN]
        ],
        more_objects=max(0, len(owned) - MAX_SHOWN),
        commands=advice.commands(key, history),
        limited=namespaces is not None,
        unchecked=unchecked,
        cut=cut,
    )


def _revision(record: Record, last: bool) -> Revision:
    worked = record.status in ("deployed", "superseded")
    return Revision(
        revision=record.revision,
        status=record.status,
        created=_when(record.created),
        changed=_when(record.changed),
        rollback=advice.rollback(record) if worked and not last else None,
    )
