"""Read what an upgrade depends on from the cluster. Read-only, metadata only, bounded."""

import json
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from typing import Any

from kubernetes.client import ApiClient, AppsV1Api, CoreV1Api, VersionApi
from kubernetes.client.exceptions import ApiException
from loguru import logger
from urllib3.exceptions import ProtocolError, ReadTimeoutError

from kubeiq.clusters import kube
from kubeiq.core.config import get_settings
from kubeiq.core.k8s import REQUEST_TIMEOUT
from kubeiq.products.upgrades import data
from kubeiq.products.upgrades.models import (
    AddonFinding,
    ApiCall,
    ApiFinding,
    Level,
    NodeFinding,
    Support,
    Unknown,
    UpgradeReport,
    Writer,
)

Minor = tuple[int, int]
MAX_OBJECTS_PER_KIND = 5000
MAX_WORKLOADS = 5000  # Deployments, and DaemonSets, read for their images
PAGE = 500
READERS = 4  # kinds listed at the same time
MAX_FINDINGS = 300
APPLIED = "kubectl apply (last applied)"
MAX_METRICS_BYTES = 64 * 1024 * 1024
MAX_COUNTER_LINES = 5000  # far more than the API server has deprecated resources
METRICS_SECONDS = 30  # for the whole of the API server's metrics page
_COUNTER = b"apiserver_requested_deprecated_apis{"
LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"
_VERSION = re.compile(r"v?(\d+)\.(\d+)")
_TAG = re.compile(r":v?(\d+)\.(\d+)(?:\.(\d+))?[^@]*(?:@|$)")
_DEPRECATED = re.compile(r"^apiserver_requested_deprecated_apis\{([^}]*)\}\s+([0-9.e+]+)")
_LABEL = re.compile(r'(\w+)="([^"]*)"')
_ORDER: dict[Level, int] = {"blocker": 0, "warning": 1, "info": 2, "ok": 3}


def minor_of(version: str) -> Minor | None:
    match = _VERSION.match(version or "")
    return (int(match.group(1)), int(match.group(2))) if match else None


def show(minor: Minor) -> str:
    return f"{minor[0]}.{minor[1]}"


def targets_from(current: Minor) -> list[Minor]:
    """The next three minor versions. The control plane moves one at a time; looking further
    shows what is coming."""
    return [(current[0], current[1] + step) for step in (1, 2, 3)]


# --- APIs -------------------------------------------------------------------------------------


def writers_of(metadata: dict[str, Any]) -> list[Writer]:
    """Every manager that wrote this object and the API version it used. managedFields records
    it for each write, whoever made it: Helm, kubectl, Argo CD, an operator."""
    found = []
    for entry in metadata.get("managedFields") or []:
        version = entry.get("apiVersion")
        if not version or entry.get("manager") in kube.OUR_MANAGERS:
            continue
        at = entry.get("time")
        found.append(
            Writer(
                manager=str(entry.get("manager") or "unknown")[:80],
                api_version=version,
                at=datetime.fromisoformat(at.replace("Z", "+00:00")) if at else None,
            )
        )
    applied = (metadata.get("annotations") or {}).get(LAST_APPLIED)
    if applied and len(applied) < 262_144:
        try:
            version = json.loads(applied).get("apiVersion")
        except (ValueError, AttributeError):
            version = None
        if version:
            found.append(Writer(manager=APPLIED, api_version=version))
    return found


def _advice(removed: data.RemovedApi, writers: list[Writer], served: bool) -> str:
    who = sorted({w.manager for w in writers})
    by = f"{', '.join(who[:3])} wrote" if who else "Something wrote"
    if removed.replacement is None:
        return f"{by} it with {removed.api_version}. {removed.note}"
    tool = (
        "Update the chart to a version that uses"
        if any("helm" in w.lower() for w in who)
        else "Change the manifest in its source to"
    )
    after = "" if served else ". The cluster already stores it in the new version"
    return (
        f"{by} it with {removed.api_version}. {tool} {removed.replacement}, then apply it "
        f"again{after}"
    )


def api_findings(
    api: ApiClient, current: Minor, target: Minor
) -> tuple[list[ApiFinding], list[Unknown], int, bool]:
    """Objects whose writers still use an API version that the target (or the cluster's own
    version) no longer has. An object written with a removed version keeps working, because the
    cluster stores it in the new one, but the next ``helm upgrade`` or ``kubectl apply`` of the
    old manifest fails. That is the outage this finds before the upgrade."""
    by_kind: dict[str, list[data.RemovedApi]] = {}
    for removed in data.REMOVED_APIS:
        for kind in removed.kinds:
            if kind in data.KIND_HOME:
                by_kind.setdefault(kind, []).append(removed)
    findings: list[ApiFinding] = []
    unknown: list[Unknown] = []
    scanned = 0
    preferred: dict[str, str] = {}  # for this check only: a cluster's versions change

    def fetch(kind: str) -> tuple[list[dict[str, Any]], bool] | Exception:
        group, resource, _ = data.KIND_HOME[kind]
        try:
            return _list_metadata(api, group, _preferred(api, group, preferred), resource)
        except Exception as exc:
            return exc

    # Some thirty kinds, each a list or more: read a few at a time, or a far cluster times out.
    with ThreadPoolExecutor(max_workers=READERS) as pool:
        answers = list(pool.map(fetch, by_kind))
    if by_kind and all(isinstance(a, ApiException) and a.status == 404 for a in answers):
        # No cluster lacks every one of these kinds. Something else is answering.
        unknown.append(
            Unknown(
                what="Objects written with APIs that are going away",
                why=(
                    'The cluster answered "not found" for every kind KubeiQ asked for, which a '
                    "Kubernetes API server does not do. Something between KubeiQ and the cluster "
                    "may be answering in its place"
                ),
            )
        )
    for (kind, removals), answer in zip(by_kind.items(), answers, strict=True):
        group, resource, namespaced = data.KIND_HOME[kind]
        going = {r.api_version: r for r in removals}
        if isinstance(answer, ApiException):
            if answer.status != 404:  # 404: the cluster does not have this kind at all
                unknown.append(Unknown(what=f"{kind} objects", why=_why(answer)))
            continue
        if isinstance(answer, Exception):
            unknown.append(Unknown(what=f"{kind} objects", why=type(answer).__name__))
            continue
        items, more = answer
        scanned += len(items)
        if more:
            unknown.append(_cut(kind, len(items)))
        for item in items:
            metadata = item.get("metadata") or {}
            old = [w for w in writers_of(metadata) if w.api_version in going]
            if not old:
                continue
            # The oldest removal among the versions its writers used decides how urgent it is.
            removed = min((going[w.api_version] for w in old), key=lambda r: r.removed_in)
            level: Level = "blocker" if removed.removed_in <= target else "warning"
            if all(w.manager == APPLIED for w in old):
                # Only the annotation of a past ``kubectl apply`` says so, and whoever writes the
                # object today uses a version that stays. Worth a look; it blocks nothing.
                level = "warning"
            namespace = metadata.get("namespace") if namespaced else None
            name = str(metadata.get("name") or "")
            where = f" -n {namespace}" if namespace else ""
            findings.append(
                ApiFinding(
                    level=level,
                    kind=kind,
                    namespace=namespace,
                    name=name,
                    api_version=removed.api_version,
                    removed_in=show(removed.removed_in),
                    replacement=removed.replacement,
                    writers=old[:5],
                    advice=_advice(removed, old, removed.removed_in > current),
                    command=f"kubectl get {resource}.{group or 'core'} {name}{where} -o yaml"
                    if kube._NAME.fullmatch(name)
                    else None,
                )
            )
    gone, missing, read = _gone_kinds(api, target)
    findings += gone
    unknown += missing
    scanned += read
    findings.sort(key=lambda f: (_ORDER[f.level], f.kind, f.namespace or "", f.name))
    cut = len(findings) > MAX_FINDINGS  # blockers sort first, so what is left out is no worse
    return findings[:MAX_FINDINGS], unknown, scanned, cut


def _why(exc: ApiException) -> str:
    return "KubeiQ is not allowed to list them" if exc.status == 403 else f"HTTP {exc.status}"


def _cut(kind: str, read: int) -> Unknown:
    return Unknown(
        what=f"{kind} objects after the first {read}",
        why=(
            f"The cluster has more {kind} objects than KubeiQ reads in one check, so the rest "
            "were not looked at. One of them may still be written with a removed API version"
        ),
    )


def _gone_kinds(api: ApiClient, target: Minor) -> tuple[list[ApiFinding], list[Unknown], int]:
    """Objects of kinds that no version serves any more, such as PodSecurityPolicy on a cluster
    older than 1.25. Nothing takes them over, so each one is in the way of the upgrade."""
    findings: list[ApiFinding] = []
    unknown: list[Unknown] = []
    scanned = 0
    for kind, (group, version, resource, namespaced) in data.GONE.items():
        removed = next(
            r
            for r in data.REMOVED_APIS
            if kind in r.kinds and r.api_version == f"{group}/{version}"
        )
        try:
            items, more = _list_metadata(api, group, version, resource)
        except ApiException as exc:
            if exc.status != 404:  # 404: this cluster no longer has the kind, as expected
                unknown.append(Unknown(what=f"{kind} objects", why=_why(exc)))
            continue
        except Exception as exc:
            unknown.append(Unknown(what=f"{kind} objects", why=type(exc).__name__))
            continue
        scanned += len(items)
        if more:
            unknown.append(_cut(kind, len(items)))
        for item in items:
            metadata = item.get("metadata") or {}
            name = str(metadata.get("name") or "")
            namespace = metadata.get("namespace") if namespaced else None
            where = f" -n {namespace}" if namespace else ""
            findings.append(
                ApiFinding(
                    level="blocker" if removed.removed_in <= target else "warning",
                    kind=kind,
                    namespace=namespace,
                    name=name,
                    api_version=removed.api_version,
                    removed_in=show(removed.removed_in),
                    replacement=None,
                    writers=writers_of(metadata)[:5],
                    advice=(
                        f"Kubernetes {show(removed.removed_in)} has no {kind} at all. "
                        f"{removed.note}, then remove this object"
                    ),
                    command=f"kubectl get {resource}.{group} {name}{where} -o yaml"
                    if kube._NAME.fullmatch(name)
                    else None,
                )
            )
    return findings, unknown, scanned


def _list_metadata(
    api: ApiClient, group: str, version: str, resource: str
) -> tuple[list[dict[str, Any]], bool]:
    """The objects of a kind, metadata only, and whether there are more than were read."""
    path = kube.resource_path(group, version, resource)
    items: list[dict[str, Any]] = []
    token: str | None = None
    while True:
        query: list[tuple[str, Any]] = [("limit", PAGE)]
        if token:
            query.append(("continue", token))
        page = kube.request(api, "GET", path, query=query, accept=kube.METADATA_LIST)
        items.extend(page.get("items") or [])
        token = (page.get("metadata") or {}).get("continue")
        if not token:
            return items, False
        if len(items) >= MAX_OBJECTS_PER_KIND:
            return items, True


def _preferred(api: ApiClient, group: str, known: dict[str, str]) -> str:
    if not group:
        return "v1"
    if group not in known:
        found = kube.request(api, "GET", f"/apis/{group}")
        known[group] = (found.get("preferredVersion") or {}).get("version") or "v1"
    return known[group]


def api_calls(api: ApiClient, target: Minor) -> tuple[list[ApiCall], Unknown | None]:
    """Deprecated APIs something still calls, from the API server's own counter. It covers
    clients no manifest shows: controllers, CI jobs, scripts."""
    try:
        text = _counter_lines(api)
    except TimeoutError:
        return [], Unknown(
            what="Calls to deprecated APIs",
            why=(
                f"The API server's metrics did not arrive within {METRICS_SECONDS} seconds, so "
                "KubeiQ stopped reading them"
            ),
        )
    except ApiException as exc:
        why = (
            "KubeiQ's account may not read the API server's metrics. Allow `get` on the "
            "non-resource URL /metrics to see which clients still call old APIs"
            if exc.status in (401, 403)
            else f"The API server answered HTTP {exc.status}"
        )
        return [], Unknown(what="Calls to deprecated APIs", why=why)
    except Exception as exc:
        return [], Unknown(what="Calls to deprecated APIs", why=type(exc).__name__)
    return parse_api_calls(text, target), None


def _counter_lines(api: ApiClient) -> str:
    """The lines of the API server's metrics that count calls to deprecated APIs. The whole
    page is megabytes, most of it histograms: it is read as it arrives, only these lines are
    kept, and the reading ends at a size and at a time. ``TimeoutError`` when it took too long;
    a page cut at the size limit is an error too, since the lines may lie after the cut."""
    until = time.monotonic() + METRICS_SECONDS
    raw = kube.open_stream(api, "/metrics", accept="text/plain", read_timeout=METRICS_SECONDS)
    kept: list[str] = []
    try:
        # Bounded by the bytes and the time that arrive, whatever is in them.
        for line in kube.lines(raw, max_bytes=MAX_METRICS_BYTES, until=until):
            if line.startswith(_COUNTER) and len(kept) < MAX_COUNTER_LINES:
                kept.append(line.decode(errors="replace"))
    except (ReadTimeoutError, ProtocolError, kube.StreamCutError) as exc:
        raise TimeoutError from exc
    finally:
        kube.abandon(raw)  # read to its end or not: megabytes may still be on their way
    return "\n".join(kept)


def parse_api_calls(text: str, target: Minor) -> list[ApiCall]:
    seen: set[tuple[str, str, str]] = set()
    for line in text.splitlines():
        if not line.startswith("apiserver_requested_deprecated_apis{"):
            continue
        match = _DEPRECATED.match(line)
        if not match:
            continue
        labels = dict(_LABEL.findall(match.group(1)))
        if labels.get("subresource"):
            continue  # status and scale follow their resource
        group, version = labels.get("group", ""), labels.get("version", "")
        api_version = f"{group}/{version}" if group else version
        seen.add((api_version, labels.get("resource", ""), labels.get("removed_release", "")))
    calls = []
    for api_version, resource, removed_release in seen:
        removed = minor_of(removed_release)
        known = next(
            (
                r.replacement
                for r in data.REMOVED_APIS
                if r.api_version == api_version and resource in _resources(r)
            ),
            data.DEPRECATED.get((api_version, resource)),
        )
        calls.append(
            ApiCall(
                level="blocker" if removed and removed <= target else "warning",
                api_version=api_version,
                resource=resource,
                removed_in=show(removed) if removed else None,
                replacement=known,
            )
        )
    return sorted(calls, key=lambda c: (_ORDER[c.level], c.api_version, c.resource))


def _resources(removed: data.RemovedApi) -> set[str]:
    """The resource names of a removal's kinds, as the API server's counter labels them."""
    names = set()
    for kind in removed.kinds:
        if kind in data.KIND_HOME:
            names.add(data.KIND_HOME[kind][1])
        elif kind in data.GONE:
            names.add(data.GONE[kind][2])
        elif kind in data.COUNTED_RESOURCES:
            names.add(data.COUNTED_RESOURCES[kind])
    return names


# --- Add-ons ----------------------------------------------------------------------------------


def image_version(image: str) -> tuple[int, int] | None:
    match = _TAG.search(image.rsplit("/", 1)[-1] if "/" in image else image)
    return (int(match.group(1)), int(match.group(2))) if match else None


def _workload_images(api: ApiClient) -> tuple[list[tuple[str, str]], list[str]]:
    """(where, image) of every Deployment and DaemonSet container, since an add-on is one of
    those, and the kinds the cluster has more of than were read."""
    apps = AppsV1Api(api)
    found: list[tuple[str, str]] = []
    cut: list[str] = []
    for kind, call in (
        ("Deployment", apps.list_deployment_for_all_namespaces),
        ("DaemonSet", apps.list_daemon_set_for_all_namespaces),
    ):
        token: str | None = None
        read = 0
        while True:
            more: dict[str, Any] = {"_continue": token} if token else {}
            page = call(_request_timeout=REQUEST_TIMEOUT, limit=PAGE, **more)
            for item in page.items:
                meta, spec = item.metadata, item.spec
                pod = spec.template.spec if spec and spec.template else None
                if meta is None or pod is None:
                    continue
                where = f"{kind}/{meta.namespace}/{meta.name}"
                for container in pod.containers or []:
                    if container.image:
                        found.append((where, container.image))
            read += len(page.items)
            token = getattr(page.metadata, "_continue", None) if page.metadata else None
            if not token:
                break
            if read >= MAX_WORKLOADS:
                cut.append(kind)
                break
    return found, cut


def addon_findings(
    images: list[tuple[str, str]], current: Minor, target: Minor
) -> list[AddonFinding]:
    """One line per add-on: of all the workloads that run its image, the one in the worst state.
    Anybody can name an image ``kube-proxy``, so the first one found does not get to answer for
    the rest; among equals, the one in ``kube-system`` is shown."""
    worst: dict[str, AddonFinding] = {}
    for where, image in images:
        repository = image.split("@")[0].rsplit(":", 1)[0] if ":" in image.split("/")[-1] else image
        addon = next((a for a in data.ADDONS if any(p in repository for p in a.images)), None)
        if addon is None:
            continue
        version = image_version(image)
        level, summary = _judge(addon, version, current, target)
        finding = AddonFinding(
            level=level,
            id=addon.id,
            name=addon.name,
            version=show(version) if version else None,
            image=image[:300],
            where=where,
            summary=summary,
            link=addon.link,
        )
        held = worst.get(addon.id)
        if held is None or _rank(finding) < _rank(held):
            worst[addon.id] = finding
    return sorted(worst.values(), key=lambda f: (_ORDER[f.level], f.name))


def _rank(finding: AddonFinding) -> tuple[int, bool]:
    return _ORDER[finding.level], "/kube-system/" not in finding.where


def _judge(
    addon: data.Addon, version: Minor | None, current: Minor, target: Minor
) -> tuple[Level, str]:
    if addon.rule == "retired":
        return "info", addon.note  # it keeps working through the upgrade; worth knowing
    if version is None:
        return "info", (
            "KubeiQ could not read its version from the image tag. Check it against the "
            "project's supported versions"
        )
    if addon.rule == "match_minor":
        if version == target:
            return "ok", f"Version {show(version)} already matches Kubernetes {show(target)}"
        return "warning", (
            f"Version {show(version)} is for Kubernetes {show(version)}. {addon.note}: it needs "
            f"{show(target)}.x after the upgrade"
        )
    if addon.rule == "skew":
        if version > current:
            return "blocker", f"Version {show(version)} is newer than the API server. {addon.note}"
        behind = target[1] - version[1]
        if behind > data.node_skew(version):
            return "blocker", (
                f"Version {show(version)} would be {behind} minor versions behind Kubernetes "
                f"{show(target)}. {addon.note}"
            )
        return "ok", f"Version {show(version)} stays within the allowed skew"
    if addon.rule == "minimum":
        newest = addon.minimum[0][0]
        row = next((m for m in addon.minimum if m[0] == version), None)
        if row is None:
            if version > newest:
                return "ok", f"Version {show(version)} is newer than KubeiQ's table, which is fine"
            return "warning", (
                f"Version {show(version)} is older than every release KubeiQ knows as supported. "
                "Upgrade it first"
            )
        return "ok", (f"Version {show(version)} supports Kubernetes {show(row[1])} and newer")
    return "info", (
        f"Version {show(version)} found. KubeiQ has no rule for it: check that it supports "
        f"Kubernetes {show(target)} in the project's own documentation"
    )


# --- Nodes ------------------------------------------------------------------------------------


def node_findings(kubelets: dict[str, str], current: Minor, target: Minor) -> list[NodeFinding]:
    """``kubelets``: node name -> kubelet version."""
    too_old, newer, unread = [], [], []
    for node, version in sorted(kubelets.items()):
        minor = minor_of(version)
        if minor is None:
            unread.append(node)
        elif minor > current:
            newer.append(node)
        elif target[1] - minor[1] > data.node_skew(minor) or minor[0] != target[0]:
            too_old.append(node)
    findings = []
    if too_old:
        findings.append(
            NodeFinding(
                level="blocker",
                summary=(
                    f"Their kubelet would be too far behind Kubernetes {show(target)}: a kubelet "
                    f"may be {data.NODE_SKEW} minor versions older than the API server, and one "
                    f"older than {show(data.NODE_SKEW_SINCE)} only {data.NODE_SKEW_OLD}. Upgrade "
                    "these nodes first"
                ),
                nodes=too_old[:20],
                count=len(too_old),
            )
        )
    if newer:
        findings.append(
            NodeFinding(
                level="blocker",
                summary="Their kubelet is newer than the API server, which is not supported",
                nodes=newer[:20],
                count=len(newer),
            )
        )
    if unread:
        findings.append(
            NodeFinding(
                level="info",
                summary="KubeiQ could not read their kubelet version",
                nodes=unread[:20],
                count=len(unread),
            )
        )
    versions = Counter(show(m) for v in kubelets.values() if (m := minor_of(v)))
    if not findings and kubelets:
        spread = ", ".join(f"{count} on {version}" for version, count in sorted(versions.items()))
        findings.append(
            NodeFinding(
                level="ok",
                summary=f"Every kubelet stays within the allowed skew ({spread})",
                count=len(kubelets),
            )
        )
    return findings


# --- Support ----------------------------------------------------------------------------------


def provider_of(full_version: str, provider_ids: list[str]) -> data.Provider | None:
    """EKS and GKE name themselves in the version; AKS shows in the nodes' provider ids."""
    lowered = full_version.lower()
    wanted = None
    if "-eks-" in lowered:
        wanted = "eks"
    elif "-gke." in lowered:
        wanted = "gke"
    elif any(p.lower().startswith("azure://") and "/aks-" in p.lower() for p in provider_ids):
        wanted = "aks"
    return next((p for p in data.PROVIDERS if p.id == wanted), None)


def support_of(
    provider: data.Provider | None, current: Minor, today: date, dates_on: bool = False
) -> Support:
    """``dates_on``: show KubeiQ's own copy of the provider's calendar and prices. Nobody has
    read that copy against the provider's page, so without it the page only links there."""
    if provider is None:
        return Support(
            summary=(
                "This is not a managed service KubeiQ recognises. The Kubernetes releases page "
                f"says until when {show(current)} gets fixes"
            ),
            link="https://kubernetes.io/releases/",
        )
    if not dates_on:
        return Support(
            provider=provider.name,
            summary=(
                f"This cluster runs on {provider.name}. A version that leaves standard support "
                f"there can cost more or be upgraded for you, so check until when "
                f"{show(current)} is supported on the provider's page"
            ),
            link=provider.link,
        )
    extra = round((provider.extended_per_hour - provider.standard_per_hour) * data.HOURS_PER_MONTH)
    base = {"provider": provider.name, "link": provider.link, "as_of": data.SUPPORT_AS_OF}
    dates = provider.calendar.get(current)
    if dates is None:
        older = bool(provider.calendar) and current < min(provider.calendar)
        if older:
            return Support(
                level="blocker",
                summary=(
                    f"Kubernetes {show(current)} is older than every version in KubeiQ's "
                    f"calendar for {provider.name}: it is past standard support. {provider.note}"
                ),
                extra_per_month=extra,
                **base,
            )
        return Support(
            summary=(
                f"Kubernetes {show(current)} is not in KubeiQ's calendar for {provider.name}. "
                f"Check its dates on the provider's page. {provider.note}"
            ),
            **base,
        )
    standard, extended = (date.fromisoformat(d) for d in dates)
    fields = {"standard_until": dates[0], "extended_until": dates[1], **base}
    if today > extended:
        return Support(
            level="blocker",
            summary=f"Extended support for Kubernetes {show(current)} ended on {dates[1]}",
            **fields,
        )
    if today > standard:
        return Support(
            level="warning",
            summary=(
                f"Kubernetes {show(current)} is in extended support until {dates[1]}. That "
                f"costs about ${extra} more per month for this cluster than a version in "
                "standard support"
            ),
            extra_per_month=extra,
            **fields,
        )
    days = (standard - today).days
    return Support(
        level="warning" if days <= 60 else "ok",
        summary=(
            f"Standard support for Kubernetes {show(current)} ends on {dates[0]}, in {days} "
            f"days. After that the cluster costs about ${extra} more per month"
        ),
        extra_per_month=extra,
        **fields,
    )


# --- All of it --------------------------------------------------------------------------------


def scan(
    api: ApiClient, cluster_id: str, target: str | None, today: date | None = None
) -> UpgradeReport:
    full = VersionApi(api).get_code(_request_timeout=REQUEST_TIMEOUT).git_version
    current = minor_of(full)
    if current is None:
        raise ValueError(f"The cluster reports a version KubeiQ cannot read: {full}")
    choices = targets_from(current)
    wanted = minor_of(target) if target else None
    aim = wanted if wanted in choices else choices[0]
    unknown: list[Unknown] = []

    apis, missing, scanned, truncated = api_findings(api, current, aim)
    unknown += missing
    try:
        images, cut = _workload_images(api)
        addons = addon_findings(images, current, aim)
        if cut:
            unknown.append(
                Unknown(
                    what=f"Add-ons among the {' and '.join(f'{k}s' for k in cut)} not read",
                    why=(
                        f"The cluster has more than {MAX_WORKLOADS} of them, and KubeiQ reads "
                        "that many in one check. An add-on among the rest is not listed"
                    ),
                )
            )
    except Exception as exc:
        logger.info("Upgrade Advisor could not list workloads: {}", type(exc).__name__)
        addons = []
        unknown.append(
            Unknown(what="Add-ons", why="KubeiQ could not list Deployments and DaemonSets")
        )

    kubelets: dict[str, str] = {}
    provider_ids: list[str] = []
    try:
        for node in CoreV1Api(api).list_node(_request_timeout=REQUEST_TIMEOUT).items:
            info = node.status.node_info if node.status else None
            if node.metadata is None or not node.metadata.name:
                continue
            kubelets[node.metadata.name] = info.kubelet_version if info else ""
            if node.spec and node.spec.provider_id:
                provider_ids.append(node.spec.provider_id)
    except Exception as exc:
        logger.info("Upgrade Advisor could not list nodes: {}", type(exc).__name__)
        unknown.append(Unknown(what="Node versions", why="KubeiQ could not list nodes"))
    else:
        unread = sum(1 for version in kubelets.values() if minor_of(version) is None)
        if not kubelets or unread:
            # Nothing was judged for these nodes: that is not the same as "within the skew".
            unknown.append(
                Unknown(
                    what="Node versions",
                    why=(
                        f"KubeiQ could not read the kubelet version of {unread} of "
                        f"{len(kubelets)} nodes"
                        if kubelets
                        else "The cluster listed no nodes, so no kubelet version was checked"
                    ),
                )
            )
    nodes = node_findings(kubelets, current, aim)

    # Last: the metrics page is large, and leaving it part-way must not slow another read.
    calls, no_calls = api_calls(api, aim)
    if no_calls:
        unknown.append(no_calls)
        # Reviews and events leave no object to read: the count of calls was their only check.
        counted = sorted(
            {
                k
                for r in data.REMOVED_APIS
                if current < r.removed_in <= aim
                for k in r.kinds
                if k in data.COUNTED_ONLY
            }
        )
        if counted:
            unknown.append(
                Unknown(
                    what=f"Clients of {', '.join(counted)} in a version that {show(aim)} removes",
                    why="These leave no object to read. Only the count of calls shows them",
                )
            )

    if aim > data.APIS_COVER:
        unknown.append(
            Unknown(
                what=f"APIs removed after Kubernetes {show(data.APIS_COVER)}",
                why=(
                    f"KubeiQ's list of removed APIs ends at {show(data.APIS_COVER)}. For later "
                    "versions, the calls the API server counts are the check to trust, and the "
                    "release notes"
                ),
            )
        )
    support = support_of(
        provider_of(full, provider_ids),
        current,
        today or datetime.now(UTC).date(),
        get_settings().upgrade_provider_dates,
    )
    blockers = (
        any(f.level == "blocker" for f in apis)
        or any(c.level == "blocker" for c in calls)
        or any(a.level == "blocker" for a in addons)
        or any(n.level == "blocker" for n in nodes)
    )
    return UpgradeReport(
        cluster_id=cluster_id,
        current=show(current),
        current_full=full,
        target=show(aim),
        targets=[show(c) for c in choices],
        ready=not blockers and not unknown,
        apis=apis,
        api_calls=calls,
        addons=addons,
        nodes=nodes,
        support=support,
        unknown=unknown,
        apis_cover=show(data.APIS_COVER),
        data_checked=data.APIS_CHECKED,
        apis_source=data.APIS_SOURCE,
        scanned_objects=scanned,
        truncated=truncated,
    )
