"""What a log source is, and what may be asked of it. Everything that ends up in a query is
checked here first: names of labels and fields, the index, and the pod that is asked about."""

import re
from datetime import datetime, timedelta
from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field, SecretStr, StringConstraints, model_validator

from kubeiq.investigations.models import UtcDatetime

Kind = Literal["loki", "elasticsearch", "opensearch"]
AuthKind = Literal["none", "basic", "bearer"]
KIND_NAMES: dict[str, str] = {
    "loki": "Loki",
    "elasticsearch": "Elasticsearch",
    "opensearch": "OpenSearch",
}

MAX_LINES = 2000  # the most lines one read gives, as for live logs
MAX_RANGE = timedelta(days=31)

# A Loki label, or a field of a document. Nothing that could end a string or start another query.
_LABEL = r"[A-Za-z_][A-Za-z0-9_]{0,127}"
_FIELD = r"[A-Za-z_@][A-Za-z0-9_@-]{0,127}(?:\.[A-Za-z_@][A-Za-z0-9_@-]{0,127}){0,9}"
FieldName = Annotated[str, StringConstraints(pattern=rf"^(?:{_LABEL}|{_FIELD})$", max_length=255)]
_LOKI_LABEL = re.compile(rf"^{_LABEL}$")
# One or more index names or patterns, separated by commas. No leading "-", "_" or "+".
_INDEX = re.compile(r"^[a-z0-9*][a-z0-9._*-]{0,127}(?:,[a-z0-9*][a-z0-9._*-]{0,127}){0,9}$")
_TENANT = re.compile(r"^[A-Za-z0-9_.!*'()|-]{1,150}$")
_NAMESPACE = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_POD = r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?"


class Fields(BaseModel):
    """How the store names what KubeiQ filters on. Every install differs."""

    namespace: FieldName
    pod: FieldName
    container: FieldName
    # Documents only (Elasticsearch, OpenSearch): where the time and the line are.
    timestamp: FieldName = "@timestamp"
    message: FieldName = "message"


DEFAULT_FIELDS: dict[str, Fields] = {
    "loki": Fields(namespace="namespace", pod="pod", container="container"),
    "elasticsearch": Fields(
        namespace="kubernetes.namespace_name",
        pod="kubernetes.pod_name",
        container="kubernetes.container_name",
    ),
    "opensearch": Fields(
        namespace="kubernetes.namespace_name",
        pod="kubernetes.pod_name",
        container="kubernetes.container_name",
    ),
}
DEFAULT_INDEX = "logstash-*"

ClusterId = Annotated[str, StringConstraints(min_length=1, max_length=512)]
NEEDS_LABEL = (
    "A source for more than one cluster needs the label that tells the clusters apart. "
    "Without it a read would also match pods of the same name in the other clusters"
)


class LogSourceIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    kind: Kind
    url: str = Field(min_length=1, max_length=2000)
    auth: AuthKind = "none"
    username: str | None = Field(default=None, max_length=255)
    # The password (basic) or the token (bearer). None keeps the saved one.
    secret: SecretStr | None = Field(default=None, min_length=1, max_length=16_384)
    tenant: str | None = Field(default=None, max_length=150)  # Loki: X-Scope-OrgID
    index: str | None = Field(default=None, max_length=1300)  # Elasticsearch, OpenSearch
    clusters: list[ClusterId] = Field(default_factory=list, max_length=200)  # empty: every cluster
    fields: Fields | None = None  # None: the usual names for this kind
    # The label that tells clusters apart in the store. Needed unless exactly one cluster is named.
    cluster_field: FieldName | None = None
    # That label's value for each cluster. A cluster without one is asked for by its ID.
    cluster_values: dict[ClusterId, Annotated[str, StringConstraints(max_length=512)]] = Field(
        default_factory=dict, max_length=200
    )
    # As sent before values were kept per cluster: the value of the one cluster that is named.
    cluster_value: str | None = Field(default=None, max_length=512)
    ca_cert: str | None = Field(default=None, max_length=100_000)

    @model_validator(mode="after")
    def _fits_its_kind(self) -> Self:
        self.name = self.name.strip()
        if not self.name or not self.name.isprintable():
            raise ValueError("Give the source a name")
        fields = self.fields or DEFAULT_FIELDS[self.kind]
        if self.kind == "loki":
            names = [fields.namespace, fields.pod, fields.container, self.cluster_field]
            if not all(_LOKI_LABEL.match(n) for n in names if n):
                raise ValueError("A Loki label has letters, digits and _ only, such as pod_name")
            self.index = None
            tenant = (self.tenant or "").strip()
            if tenant and not _TENANT.match(tenant):
                raise ValueError("The tenant ID holds characters that Loki does not allow")
            self.tenant = tenant or None
        else:
            self.tenant = None
            self.index = (self.index or DEFAULT_INDEX).strip()
            if not _INDEX.match(self.index):
                raise ValueError("Enter an index or a pattern, such as logstash-* or logs-app-*")
        self.username = (self.username or "").strip() or None
        if self.auth == "basic":
            if not self.username or ":" in self.username or not self.username.isprintable():
                raise ValueError("Enter the username")
        else:
            self.username = None
        self._one_cluster_per_read()
        self.ca_cert = (self.ca_cert or "").strip() or None
        return self

    def _one_cluster_per_read(self) -> None:
        """A read must never match another cluster's pods: a source that covers more than one
        cluster (or every cluster) has a cluster label, and each cluster its own value."""
        self.clusters = sorted(set(self.clusters))
        values = {c: v.strip() for c, v in self.cluster_values.items() if v.strip()}
        single = (self.cluster_value or "").strip()
        if single:
            if len(self.clusters) != 1:
                raise ValueError("Give each cluster its own value for the cluster's label")
            values.setdefault(self.clusters[0], single)
        self.cluster_value = None
        if not self.cluster_field:
            if values:
                raise ValueError("Give the cluster's label too, or leave its values empty")
            if len(self.clusters) != 1:
                raise ValueError(NEEDS_LABEL)
        elif self.clusters:
            values = {c: values.get(c, c) for c in self.clusters}
        if not all(v.isprintable() for v in values.values()):
            raise ValueError("A cluster's value holds characters that cannot be used")
        if len(set(values.values())) != len(values):
            raise ValueError("Two clusters have the same value. Give each cluster its own")
        self.cluster_values = values


class LogSourceOut(BaseModel):
    id: str
    name: str
    kind: Kind
    url: str
    auth: AuthKind
    username: str | None = None
    secret_set: bool = False
    tenant: str | None = None
    index: str | None = None
    clusters: list[str] = Field(default_factory=list)
    fields: Fields
    cluster_field: str | None = None
    cluster_values: dict[str, str] = Field(default_factory=dict)
    # Why it answers for no cluster until an admin edits it (a row from before ADR 0056's
    # amendment that covers several clusters without telling them apart).
    problem: str | None = None
    ca_cert: str | None = None  # a certificate is public
    created_by: str
    updated_at: UtcDatetime


class TestResult(BaseModel):
    ok: bool
    message: str
    detail: str | None = None  # what the store itself said, for the admin
    warning: str | None = None  # it works, but reads could mix clusters or find nothing


class Coverage(BaseModel):
    """Whether a cluster has a log source, for the log view. No address, no credentials."""

    covered: bool
    name: str | None = None
    kind: Kind | None = None


class HistoryQuery(BaseModel):
    """What to read. KubeiQ builds the store's query from these; nobody passes a query in."""

    namespace: Annotated[str, StringConstraints(pattern=rf"^{_NAMESPACE}$")]
    pod: Annotated[str, StringConstraints(pattern=rf"^{_POD}$")]
    # True: every pod whose name starts with ``pod`` (the pods of a Job that are gone).
    prefix: bool = False
    container: Annotated[str, StringConstraints(pattern=rf"^{_NAMESPACE}$")] | None = None
    start: datetime
    end: datetime
    limit: int = Field(default=500, ge=1, le=MAX_LINES)

    @model_validator(mode="after")
    def _a_real_range(self) -> Self:
        if self.start.tzinfo is None or self.end.tzinfo is None:
            raise ValueError("Times need a time zone")
        if not self.start < self.end or self.end - self.start > MAX_RANGE:
            raise ValueError("The range must be between a moment and 31 days")
        return self


class HistoryLine(BaseModel):
    at: int  # nanoseconds since 1970
    pod: str
    container: str
    text: str


class History(BaseModel):
    source: str
    kind: Kind
    lines: list[HistoryLine]  # oldest first
    truncated: bool = False  # there were more lines in the range than the limit
