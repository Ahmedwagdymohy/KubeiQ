"""Evidence beyond pods and workloads: claims, Jobs, CronJobs, autoscalers, Ingresses,
storage classes, admission webhooks and cert-manager certificates."""

from datetime import datetime
from typing import Any

from kubernetes.client import ApiClient
from pydantic import BaseModel, Field

from kubeiq.collectors import listing
from kubeiq.collectors.models import (
    AutoscalerSnapshot,
    CertificateSnapshot,
    ClaimSnapshot,
    Condition,
    CronJobSnapshot,
    Gap,
    IngressBackend,
    IngressSnapshot,
    JobSnapshot,
    Scope,
    WebhookSnapshot,
    make_ref,
)
from kubeiq.security.redaction import redact

_DEFAULT_CLASS = "storageclass.kubernetes.io/is-default-class"
_KINDS = [
    "jobs",
    "cronjobs",
    "persistentvolumeclaims",
    "ingresses",
    "horizontalpodautoscalers",
    "storageclasses",
    "validatingwebhookconfigurations",
    "mutatingwebhookconfigurations",
]
# Kinds older connections may not be allowed to read; rules cope without them.
_OPTIONAL = {"validatingwebhookconfigurations", "mutatingwebhookconfigurations"}


class Extras(BaseModel):
    claims: list[ClaimSnapshot] = Field(default_factory=list)
    jobs: list[JobSnapshot] = Field(default_factory=list)
    cronjobs: list[CronJobSnapshot] = Field(default_factory=list)
    autoscalers: list[AutoscalerSnapshot] = Field(default_factory=list)
    ingresses: list[IngressSnapshot] = Field(default_factory=list)
    certificates: list[CertificateSnapshot] = Field(default_factory=list)
    webhooks: list[WebhookSnapshot] = Field(default_factory=list)
    storage_classes: list[str] | None = None
    default_storage_class: str | None = None
    gaps: list[Gap] = Field(default_factory=list)


def collect(api: ApiClient, scope: Scope) -> Extras:
    found, gaps = listing.list_kinds(api, scope, _KINDS)
    failed = {g.collector for g in gaps}
    classes = found["storageclasses"]
    return Extras(
        claims=[claim(c) for c in found["persistentvolumeclaims"]],
        jobs=[job(j) for j in found["jobs"]],
        cronjobs=[cron_job(c) for c in found["cronjobs"]],
        autoscalers=[autoscaler(h) for h in found["horizontalpodautoscalers"]],
        ingresses=[ingress(i) for i in found["ingresses"]],
        certificates=[certificate(c) for c in listing.list_certificates(api, scope)],
        webhooks=[
            webhook("validatingwebhookconfiguration", w)
            for w in found["validatingwebhookconfigurations"]
        ]
        + [
            webhook("mutatingwebhookconfiguration", w)
            for w in found["mutatingwebhookconfigurations"]
        ],
        storage_classes=None if "storageclasses" in failed else [c.metadata.name for c in classes],
        default_storage_class=next(
            (
                c.metadata.name
                for c in classes
                if (c.metadata.annotations or {}).get(_DEFAULT_CLASS) == "true"
            ),
            None,
        ),
        gaps=[g for g in gaps if g.collector not in _OPTIONAL],
    )


def claim(c: Any) -> ClaimSnapshot:
    requests = (c.spec.resources.requests or {}) if c.spec.resources else {}
    return ClaimSnapshot(
        ref=make_ref("PersistentVolumeClaim", c.metadata.namespace, c.metadata.name),
        name=c.metadata.name,
        namespace=c.metadata.namespace,
        phase=(c.status and c.status.phase) or "Unknown",
        storage_class=c.spec.storage_class_name,
        size=requests.get("storage"),
        access_modes=list(c.spec.access_modes or []),
    )


def job(j: Any) -> JobSnapshot:
    status = j.status
    conditions = status.conditions or []
    failed = next((c for c in conditions if c.type == "Failed" and c.status == "True"), None)
    owner = next((o for o in j.metadata.owner_references or [] if o.controller), None)
    return JobSnapshot(
        ref=make_ref("Job", j.metadata.namespace, j.metadata.name),
        name=j.metadata.name,
        namespace=j.metadata.namespace,
        owner=f"{owner.kind}/{owner.name}" if owner else None,
        active=status.active or 0,
        succeeded=status.succeeded or 0,
        failed=status.failed or 0,
        complete=any(c.type == "Complete" and c.status == "True" for c in conditions),
        failed_reason=failed.reason if failed else None,
        failed_message=redact(failed.message or "") if failed else None,
        backoff_limit=j.spec.backoff_limit,
        deadline_seconds=j.spec.active_deadline_seconds,
    )


def cron_job(c: Any) -> CronJobSnapshot:
    status = c.status
    return CronJobSnapshot(
        ref=make_ref("CronJob", c.metadata.namespace, c.metadata.name),
        name=c.metadata.name,
        namespace=c.metadata.namespace,
        schedule=c.spec.schedule,
        suspended=bool(c.spec.suspend),
        active=len((status and status.active) or []),
        last_schedule=status.last_schedule_time if status else None,
        last_success=getattr(status, "last_successful_time", None) if status else None,
        starting_deadline_seconds=c.spec.starting_deadline_seconds,
    )


def autoscaler(h: Any) -> AutoscalerSnapshot:
    target = h.spec.scale_target_ref
    status = h.status
    return AutoscalerSnapshot(
        ref=make_ref("HorizontalPodAutoscaler", h.metadata.namespace, h.metadata.name),
        name=h.metadata.name,
        namespace=h.metadata.namespace,
        target=make_ref(target.kind, h.metadata.namespace, target.name),
        min_replicas=h.spec.min_replicas or 1,
        max_replicas=h.spec.max_replicas,
        current=(status and status.current_replicas) or 0,
        desired=(status and status.desired_replicas) or 0,
        conditions=[
            Condition(
                type=c.type, status=c.status, reason=c.reason, message=redact(c.message or "")
            )
            for c in (status and status.conditions) or []
        ],
    )


def ingress(i: Any) -> IngressSnapshot:
    backends: list[IngressBackend] = []

    def add(backend: Any, pointer: str, host: str | None = None, path: str | None = None) -> None:
        service = backend and backend.service
        if not service:
            return
        port = service.port and (service.port.number or service.port.name)
        backends.append(
            IngressBackend(
                service=service.name,
                port=str(port) if port else None,
                pointer=f"{pointer}/service/name",
                host=host,
                path=path,
            )
        )

    add(i.spec.default_backend, "/spec/defaultBackend")
    for r, rule in enumerate(i.spec.rules or []):
        for p, path in enumerate(rule.http.paths if rule.http else []):
            add(path.backend, f"/spec/rules/{r}/http/paths/{p}/backend", rule.host, path.path)
    return IngressSnapshot(
        ref=make_ref("Ingress", i.metadata.namespace, i.metadata.name),
        name=i.metadata.name,
        namespace=i.metadata.namespace,
        class_name=i.spec.ingress_class_name,
        backends=backends,
        tls_secrets=[t.secret_name for t in i.spec.tls or [] if t.secret_name],
    )


def webhook(kind: Any, config: Any) -> WebhookSnapshot:
    hooks = config.webhooks or []
    return WebhookSnapshot(
        kind=kind,
        name=config.metadata.name,
        webhooks=[h.name for h in hooks],
        policies=[h.failure_policy or "Fail" for h in hooks],
    )


def certificate(item: dict[str, Any]) -> CertificateSnapshot:
    meta, status = item.get("metadata") or {}, item.get("status") or {}
    ready = next((c for c in status.get("conditions") or [] if c.get("type") == "Ready"), None)
    not_after = status.get("notAfter")
    return CertificateSnapshot(
        ref=make_ref("Certificate", meta.get("namespace"), meta.get("name", "")),
        name=meta.get("name", ""),
        namespace=meta.get("namespace", ""),
        ready=ready is None or ready.get("status") == "True",
        message=redact(ready.get("message") or "") if ready else None,
        not_after=datetime.fromisoformat(not_after.replace("Z", "+00:00")) if not_after else None,
        dns_names=list((item.get("spec") or {}).get("dnsNames") or []),
    )
