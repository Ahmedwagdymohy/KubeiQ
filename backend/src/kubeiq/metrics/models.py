"""What an admin saves for a cluster's metrics, and what a query returns."""

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

MAX_SERIES = 50  # per query; the rest is cut and the result says so
MAX_POINTS = 240  # per series; a range query's step is widened to stay under it
MAX_QUERY_CHARS = 2000
_HEADER = re.compile(r"^[A-Za-z0-9-]{1,64}$")
# Headers a tenant or gateway needs (Mimir, Cortex, Thanos, Grafana Cloud). Never the ones
# that decide where a request goes or who it is from.
_REFUSED_HEADERS = {"host", "authorization", "cookie", "content-length", "transfer-encoding"}
_DNS = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")


class MetricsConfig(BaseModel):
    """Where a cluster's metrics are.

    ``url``: an address KubeiQ reaches itself (Prometheus, VictoriaMetrics, Mimir, Thanos,
    Grafana Cloud), ending where ``/api/v1/query`` begins.
    ``service``: a Service inside the cluster, reached through the cluster's own API server, so
    it works wherever KubeiQ can reach the cluster, the KubeiQ Agent included.
    """

    mode: Literal["url", "service"]
    url: str | None = Field(default=None, max_length=512)
    namespace: str | None = None
    service: str | None = None
    port: int | None = Field(default=None, ge=1, le=65535)
    scheme: Literal["http", "https"] = "http"
    path_prefix: str = Field(default="", max_length=128)  # service mode: e.g. "/prometheus"
    auth: Literal["none", "bearer", "basic"] = "none"
    username: str | None = Field(default=None, max_length=254)
    headers: dict[str, str] = Field(default_factory=dict)

    @field_validator("url")
    @classmethod
    def _url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip().rstrip("/")
        if not re.match(r"^https?://[^\s/?#]+[^\s?#]*$", value):
            raise ValueError("The address must start with https:// or http:// and have no query")
        if "@" in value.split("//", 1)[1].split("/", 1)[0]:
            raise ValueError("Put the user name and password in their own fields, not the address")
        return value.removesuffix("/api/v1")

    @field_validator("path_prefix")
    @classmethod
    def _prefix(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if value and (
            not re.fullmatch(r"(/[A-Za-z0-9._~-]+)+", value)
            or any(part in (".", "..") for part in value.split("/"))
        ):
            raise ValueError("The path can only hold letters, digits, . _ ~ - and /")
        return value

    @field_validator("headers")
    @classmethod
    def _headers(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > 5:
            raise ValueError("At most 5 extra headers")
        for name, text in value.items():
            if not _HEADER.fullmatch(name) or name.lower() in _REFUSED_HEADERS:
                raise ValueError(f"The header {name} cannot be set here")
            if len(text) > 256 or any(ord(c) < 32 or ord(c) == 127 for c in text):
                raise ValueError(f"The value of the header {name} is not valid")
        return value

    @model_validator(mode="after")
    def _complete(self) -> "MetricsConfig":
        if self.mode == "url":
            if not self.url:
                raise ValueError("Enter the address of the metrics endpoint")
        else:
            if not (self.namespace and self.service and self.port):
                raise ValueError("Enter the Service's namespace, name and port")
            if not _DNS.fullmatch(self.namespace) or not _DNS.fullmatch(self.service):
                raise ValueError("The namespace or Service name is not a valid Kubernetes name")
            if self.auth != "none" or self.headers:
                # The API server strips nothing and forwards nothing safely: keep this path plain.
                raise ValueError("A Service inside the cluster is read without sign-in or headers")
        if self.auth == "basic" and not self.username:
            raise ValueError("Enter the user name")
        return self


class Series(BaseModel):
    labels: dict[str, str]
    points: list[tuple[float, float]]  # (unix seconds, value); NaN and infinities are left out

    @property
    def last(self) -> float | None:
        return self.points[-1][1] if self.points else None


class QueryResult(BaseModel):
    query: str
    series: list[Series] = Field(default_factory=list)
    truncated: bool = False  # more series came back than are kept
    warnings: list[str] = Field(default_factory=list)


class MetricsError(Exception):
    """Something a person can read: the endpoint refused, timed out or answered nonsense."""
