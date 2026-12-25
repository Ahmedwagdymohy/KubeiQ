"""Shared settings and helpers for Kubernetes API calls."""

import json
from typing import Any

from kubernetes.client import ApiClient, CoreV1Api
from kubernetes.client.exceptions import ApiException

# (connect, read) timeout in seconds for every API request made by collectors.
REQUEST_TIMEOUT = (5, 20)

METADATA_LIST = "application/json;as=PartialObjectMetadataList;v=v1;g=meta.k8s.io,application/json"


def get_json(
    api: ApiClient,
    path: str,
    query: list[tuple[str, str]] | None = None,
    accept: str = "application/json",
) -> dict[str, Any]:
    """GET as plain JSON. The typed client has no metadata-only lists and is slow on big ones."""
    method, url, headers, _, _ = api.param_serialize(
        method="GET",
        resource_path=path,
        query_params=query or [],
        header_params={"Accept": accept},
        auth_settings=["BearerToken"],
    )
    response = api.call_api(method, url, header_params=headers, _request_timeout=REQUEST_TIMEOUT)
    data: bytes = response.read() or b""
    if not 200 <= response.status < 300:
        raise ApiException(
            status=response.status, reason=response.reason, body=data.decode(errors="replace")
        )
    result: dict[str, Any] = json.loads(data)
    return result


def get_log(api: ApiClient, namespace: str, pod: str, container: str, most: int) -> bytes:
    """A container's log as the bytes it wrote, at most ``most``. The typed client parses a log
    that is one JSON document and returns something else."""
    response: Any = CoreV1Api(api).read_namespaced_pod_log(
        pod,
        namespace,
        container=container,
        limit_bytes=most,
        _preload_content=False,
        _request_timeout=REQUEST_TIMEOUT,
    )
    try:
        data: bytes = response.read(most)
        return data
    finally:
        response.release_conn()
