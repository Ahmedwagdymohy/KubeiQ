"""Cluster Manager's MCP tools: find an object and read it."""

import asyncio
from typing import Any

from pydantic import Field

from kubeiq.auth.deps import Principal
from kubeiq.clusters.registry import get_registry
from kubeiq.mcp.tools import Args, Cluster, Name, Namespace, Tool, ToolError, see
from kubeiq.products.manager import api as manager_api
from kubeiq.products.manager.discovery import discover
from kubeiq.products.manager.models import Kind


class SearchArgs(Args):
    cluster: Cluster
    query: str = Field(min_length=2, max_length=100, description="Part of the object's name")


class ObjectArgs(Args):
    cluster: Cluster
    kind: str = Field(
        max_length=300,
        pattern=r"^[A-Za-z][A-Za-z0-9.-]*$",
        description='Kind or resource: "Deployment", "pods", "certificates.cert-manager.io"',
    )
    name: Name
    namespace: Namespace | None = Field(
        default=None, description="Leave out for cluster-wide kinds such as Node"
    )


async def search_objects(user: Principal, args: SearchArgs) -> Any:
    see(user, args.cluster)
    hits = await manager_api.search(get_registry(), user, args.cluster, args.query)
    return [
        {"kind": h.kind, "namespace": h.namespace, "name": h.name, "group": h.group} for h in hits
    ]


async def _kind(cluster_id: str, text: str) -> Kind:
    api = await asyncio.to_thread(get_registry().api_client, cluster_id)
    want = text.lower()
    for category in await discover(cluster_id, api):
        for kind in category.kinds:
            if want in (kind.kind.lower(), kind.resource, f"{kind.resource}.{kind.group}"):
                return kind
    raise ToolError(f"This cluster has no kind {text}")


async def get_object(user: Principal, args: ObjectArgs) -> Any:
    see(user, args.cluster)
    kind = await _kind(args.cluster, args.kind)
    if kind.namespaced and not args.namespace:
        raise ToolError(f"{kind.kind} objects live in a namespace. Give the namespace")
    # A cluster-wide kind is checked as such, whatever namespace the caller put next to it.
    namespace = args.namespace if kind.namespaced else None
    detail = await manager_api.get_object(
        get_registry(),
        user,
        args.cluster,
        kind.version,
        kind.resource,
        args.name,
        kind.group,
        namespace,
    )
    obj = detail.object
    annotations = (obj.get("metadata") or {}).get("annotations") or {}
    annotations.pop("kubectl.kubernetes.io/last-applied-configuration", None)
    if detail.values_hidden:
        obj["note"] = (
            "KubeiQ never reads the values of Secrets"
            if obj["kind"] == "Secret"
            else "KubeiQ does not read Helm's records of releases, because they can hold secrets"
        )
    return obj


TOOLS = [
    Tool(
        "search_objects",
        "Search objects",
        "Find objects whose name contains a text, across kinds and the namespaces you may read.",
        SearchArgs,
        search_objects,
    ),
    Tool(
        "get_object",
        "Get an object",
        "One object as the cluster stores it, any kind, with secrets masked. Secrets come back "
        "as metadata only, never their values.",
        ObjectArgs,
        get_object,
    ),
]
