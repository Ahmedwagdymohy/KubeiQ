"""Read what an upgrade depends on from the cluster. Read-only, metadata only, bounded."""

import json
import re
from collections import Counter
from datetime import UTC, date, datetime
from typing import Any

from kubernetes.client import ApiClient, AppsV1Api, CoreV1Api, VersionApi
from kubernetes.client.exceptions import ApiException
from loguru import logger

from kubeiq.clusters import kube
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
MAX_OBJECTS_PER_KIND = 2000
MAX_FINDINGS = 300
MAX_METRICS_BYTES = 32 * 1024 * 1024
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
            found.append(Writer(manager="kubectl apply (last applied)", api_version=version))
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
    scanned, truncated = 0, False
    for kind, removals in by_kind.items():
        group, resource, namespaced = data.KIND_HOME[kind]
        going = {r.api_version: r for r in removals}
        try:
            items, more = _list_metadata(api, group, resource)
        except ApiException as exc:
            if exc.status == 404:
                continue  # the cluster does not have this kind at all
            why = (
                "KubeiQ is not allowed to list them" if exc.status == 403 else f"HTTP {exc.status}"
            )
            unknown.append(Unknown(what=f"{kind} objects", why=why))
            continue
        except Exception as exc:
            unknown.append(Unknown(what=f"{kind} objects", why=type(exc).__name__))
            continue
        scanned += len(items)
        truncated = truncated or more
        for item in items:
            metadata = item.get("metadata") or {}
            old = [w for w in writers_of(metadata) if w.api_version in going]
            if not old:
                continue
            # The oldest removal among the versions its writers used decides how urgent it is.
            removed = min((going[w.api_version] for w in old), key=lambda r: r.removed_in)
            level: Level = "blocker" if removed.removed_in <= target else "warning"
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
    findings.sort(key=lambda f: (_ORDER[f.level], f.kind, f.namespace or "", f.name))
    if len(findings) > MAX_FINDINGS:
        findings, truncated = findings[:MAX_FINDINGS], True
    return findings, unknown, scanned, truncated


def _list_metadata(api: ApiClient, group: str, resource: str) -> tuple[list[dict[str, Any]], bool]:
    """Every object of a kind, metadata only, at the version the cluster prefers."""
    version = _preferred(api, group)
    path = kube.resource_path(group, version, resource)
    items: list[dict[str, Any]] = []
    token: str | None = None
    while True:
        query: list[tuple[str, Any]] = [("limit", 500)]
        if token:
            query.append(("continue", token))
        page = kube.request(api, "GET", path, query=query, accept=kube.METADATA_LIST)
        items.extend(page.get("items") or [])
        token = (page.get("metadata") or {}).get("continue")
        if not token:
            return items, False
        if len(items) >= MAX_OBJECTS_PER_KIND:
            return items, True


_preferred_cache: dict[tuple[int, str], str] = {}


def _preferred(api: ApiClient, group: str) -> str:
    if not group:
        return "v1"
    key = (id(api), group)
    if key not in _preferred_cache:
        found = kube.request(api, "GET", f"/apis/{group}")
        _preferred_cache[key] = (found.get("preferredVersion") or {}).get("version") or "v1"
        if len(_preferred_cache) > 512:
            _preferred_cache.clear()
    return _preferred_cache[key]


def api_calls(api: ApiClient, target: Minor) -> tuple[list[ApiCall], Unknown | None]:
    """Deprecated APIs something still calls, from the API server's own counter. It covers
    clients no manifest shows: controllers, CI jobs, scripts."""
    try:
        text = kube.request(api, "GET", "/metrics", accept="text/plain", raw=True, timeout=(5, 30))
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
    return parse_api_calls(text[:MAX_METRICS_BYTES], target), None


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
                if r.api_version == api_version
                and any(data.KIND_HOME.get(k, ("", "", False))[1] == resource for k in r.kinds)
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


# --- Add-ons ----------------------------------------------------------------------------------


def image_version(image: str) -> tuple[int, int] | None:
    match = _TAG.search(image.rsplit("/", 1)[-1] if "/" in image else image)
    return (int(match.group(1)), int(match.group(2))) if match else None


def _workload_images(api: ApiClient) -> list[tuple[str, str]]:
    """(where, image) of every Deployment and DaemonSet container. Add-ons are one of those."""
    apps = AppsV1Api(api)
    found = []
    for kind, call in (
        ("Deployment", apps.list_deployment_for_all_namespaces),
        ("DaemonSet", apps.list_daemon_set_for_all_namespaces),
    ):
        for item in call(_request_timeout=REQUEST_TIMEOUT, limit=2000).items:
            meta, spec = item.metadata, item.spec
            pod = spec.template.spec if spec and spec.template else None
            if meta is None or pod is None:
                continue
            where = f"{kind}/{meta.namespace}/{meta.name}"
            for container in pod.containers or []:
                if container.image:
                    found.append((where, container.image))
    return found


def addon_findings(
    images: list[tuple[str, str]], current: Minor, target: Minor
) -> list[AddonFinding]:
    findings: list[AddonFinding] = []
    seen: set[str] = set()
    for where, image in images:
        repository = image.split("@")[0].rsplit(":", 1)[0] if ":" in image.split("/")[-1] else image
        addon = next((a for a in data.ADDONS if any(p in repository for p in a.images)), None)
        if addon is None or addon.id in seen:
            continue
        seen.add(addon.id)
        version = image_version(image)
        level, summary = _judge(addon, version, current, target)
        findings.append(
            AddonFinding(
                level=level,
                id=addon.id,
                name=addon.name,
                version=show(version) if version else None,
                image=image[:300],
                where=where,
                summary=summary,
                link=addon.link,
            )
        )
    return sorted(findings, key=lambda f: (_ORDER[f.level], f.name))


def _judge(
    addon: data.Addon, version: Minor | None, current: Minor, target: Minor
) -> tuple[Level, str]:
    if addon.rule == "retired":
        return "warning", addon.note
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
        if behind > data.KUBELET_SKEW:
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
        f"Kubernetes {show(target)} on the project's page"
    )


# --- Nodes ------------------------------------------------------------------------------------


def node_findings(kubelets: dict[str, str], current: Minor, target: Minor) -> list[NodeFinding]:
    """``kubelets``: node name -> kubelet version."""
    allowed = data.KUBELET_SKEW if target >= (1, 28) else data.KUBELET_SKEW_BEFORE_1_28
    too_old, newer, unread = [], [], []
    for node, version in sorted(kubelets.items()):
        minor = minor_of(version)
        if minor is None:
            unread.append(node)
        elif minor > current:
            newer.append(node)
        elif target[1] - minor[1] > allowed or minor[0] != target[0]:
            too_old.append(node)
    findings = []
    if too_old:
        findings.append(
            NodeFinding(
                level="blocker",
                summary=(
                    f"Their kubelet would be more than {allowed} minor versions behind "
                    f"Kubernetes {show(target)}. Upgrade these nodes first"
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


def support_of(provider: data.Provider | None, current: Minor, today: date) -> Support:
    if provider is None:
        return Support(
            summary=(
                "This is not a managed service KubeiQ recognises, so it has no support calendar "
                "for it. The Kubernetes project maintains a minor version for about 14 months"
            ),
            link="https://kubernetes.io/releases/",
        )
    extra = round((provider.extended_per_hour - provider.standard_per_hour) * data.HOURS_PER_MONTH)
    base = {"provider": provider.name, "link": provider.link, "checked": data.SUPPORT_CHECKED}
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
    calls, no_calls = api_calls(api, aim)
    if no_calls:
        unknown.append(no_calls)

    try:
        addons = addon_findings(_workload_images(api), current, aim)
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
    nodes = node_findings(kubelets, current, aim)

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
        provider_of(full, provider_ids), current, today or datetime.now(UTC).date()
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
        scanned_objects=scanned,
        truncated=truncated,
    )
