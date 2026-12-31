"""Raw Kubernetes API access for any resource kind, with strict path validation."""

import json
import re
import time
from collections.abc import Iterator
from typing import Any
from urllib.parse import quote

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException

from kubeiq.core.k8s import REQUEST_TIMEOUT

# Who managedFields says wrote KubeiQ's changes: the Python client's own name, and Apply Fix.
CLIENT_MANAGER = "OpenAPI-Generator"
FIX_MANAGER = "kubeiq-apply-fix"
# On a workload KubeiQ scaled to zero for a sleep schedule (ADR 0065): how many replicas it had.
SLEEP_NOTE = "kubeiq.io/sleep-replicas"
OUR_MANAGERS = {CLIENT_MANAGER, FIX_MANAGER}

TABLE = "application/json;as=Table;v=v1;g=meta.k8s.io,application/json"
METADATA_ONLY = "application/json;as=PartialObjectMetadata;v=v1;g=meta.k8s.io,application/json"
METADATA_LIST = "application/json;as=PartialObjectMetadataList;v=v1;g=meta.k8s.io,application/json"

# Helm keeps each revision of a release in a Secret, or a ConfigMap, with this name. Its payload
# holds the chart's values, so it is treated like a Secret's wherever it is stored (ADR 0034).
HELM_RECORD = "sh.helm.release.v1."


def hides_values(group: str, resource: str, name: str) -> bool:
    """True for objects whose content is never read: only their metadata is asked for."""
    return group == "" and (
        resource == "secrets" or (resource == "configmaps" and name.startswith(HELM_RECORD))
    )


# Every value becomes one path segment, so none may be ".", ".." or hold a separator: the HTTP
# client collapses dot segments, which would move a request out of its namespace.
_LABEL = r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
_GROUP = re.compile(rf"^(?:{_LABEL}(?:\.{_LABEL})*)?$")
_VERSION = re.compile(r"^v[0-9]+[a-z0-9]*$")
_RESOURCE = re.compile(rf"^{_LABEL}$")
_NAMESPACE = re.compile(rf"^{_LABEL}$")
_NAME = re.compile(r"^[A-Za-z0-9._:@-]+$")


class InvalidPathError(ValueError):
    pass


def _check(pattern: re.Pattern[str], value: str, what: str) -> str:
    if not pattern.fullmatch(value) or (not value.strip(".") and value) or len(value) > 253:
        raise InvalidPathError(f"Invalid {what}: {value!r}")
    return value


def resource_path(
    group: str, version: str, resource: str, namespace: str | None = None, name: str | None = None
) -> str:
    _check(_GROUP, group, "API group")
    _check(_VERSION, version, "API version")
    _check(_RESOURCE, resource, "resource")
    path = f"/api/{version}" if not group else f"/apis/{group}/{version}"
    if namespace:
        path += f"/namespaces/{quote(_check(_NAMESPACE, namespace, 'namespace'))}"
    path += f"/{resource}"
    if name:
        path += f"/{quote(_check(_NAME, name, 'name'))}"
    return path


def request(
    api: ApiClient,
    method: str,
    path: str,
    *,
    query: list[tuple[str, Any]] | None = None,
    accept: str = "application/json",
    body: Any = None,
    content_type: str | None = None,
    raw: bool = False,
    timeout: tuple[float, float] = REQUEST_TIMEOUT,
) -> Any:
    headers = {"Accept": accept}
    if content_type:
        headers["Content-Type"] = content_type
    method, url, headers, payload, _ = api.param_serialize(
        method=method,
        resource_path=path,
        query_params=query or [],
        header_params=headers,
        body=body,
        auth_settings=["BearerToken"],
    )
    response = api.call_api(
        method, url, header_params=headers, body=payload, _request_timeout=timeout
    )
    data: bytes = response.read() or b""
    if not 200 <= response.status < 300:
        raise ApiException(
            status=response.status, reason=response.reason, body=data.decode(errors="replace")
        )
    if raw:
        return data.decode("utf-8", errors="replace")
    return json.loads(data) if data else None


def open_stream(
    api: ApiClient,
    path: str,
    *,
    query: list[tuple[str, Any]] | None = None,
    accept: str = "application/json",
    read_timeout: float = 330,
) -> Any:
    """An open streaming response (a watch, followed logs). Call ``.release_conn()`` when done."""
    method, url, headers, _body, _ = api.param_serialize(
        method="GET",
        resource_path=path,
        query_params=query or [],
        header_params={"Accept": accept},
        auth_settings=["BearerToken"],
    )
    response = api.call_api(method, url, header_params=headers, _request_timeout=(10, read_timeout))
    raw = response.response  # urllib3, not read yet
    if not 200 <= response.status < 300:
        body = raw.read(1 << 20).decode(errors="replace")  # an error page, never all of it
        raise ApiException(status=response.status, reason=response.reason, body=body)
    return raw


def abandon(raw: Any) -> None:
    """Stop reading a streaming response part-way. The connection is closed, not handed back:
    one that still has an answer coming would give that answer to whoever used it next."""
    try:
        raw.close()
    finally:
        raw.release_conn()


class StreamCutError(Exception):
    """A streamed answer went past the size or the time its reader allowed."""


MAX_LINE_BYTES = 1 << 20


def lines(raw: Any, max_bytes: int | None = None, until: float | None = None) -> Iterator[bytes]:
    """Newline-separated chunks of a streaming response, as they arrive.

    ``max_bytes`` and ``until`` (a ``time.monotonic()`` moment) bound the read by what arrives,
    not by what is yielded: blank lines and a line that never ends count too. Past either, or
    past ``MAX_LINE_BYTES`` in one line when a bound is set, ``StreamCutError``."""
    bounded = max_bytes is not None or until is not None
    buffer = b""
    read = 0
    for chunk in raw.stream(4096, decode_content=True):
        read += len(chunk)
        if max_bytes is not None and read > max_bytes:
            raise StreamCutError
        if until is not None and time.monotonic() > until:
            raise StreamCutError
        buffer += chunk
        while b"\n" in buffer:
            line, buffer = buffer.split(b"\n", 1)
            if line.strip():
                yield line
        if bounded and len(buffer) > MAX_LINE_BYTES:
            raise StreamCutError
    if buffer.strip():
        yield buffer
