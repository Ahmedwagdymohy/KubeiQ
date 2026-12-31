"""Settings, Activity: export, retention and the live stream. Admins only, in person.

Everything needs its feature in the license, except looking and removing the receiver: someone
whose license ended must still be able to take an address and a secret out of KubeiQ.
"""

import asyncio
from datetime import UTC, datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import AfterValidator, BaseModel, Field, SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import plan
from kubeiq.auth import repository as audit
from kubeiq.auth.deps import AdminUser
from kubeiq.db.models import AuditEvent
from kubeiq.db.session import get_session
from kubeiq.notifications.channels import SendError
from kubeiq.settings import repository
from kubeiq.settings.crypto import encrypt
from kubeiq_ee.audit import export, retention, stream, webhook
from kubeiq_ee.audit.background import Loop
from kubeiq_ee.audit.events import EXPORT, RETENTION, STREAM, newest_id

SessionDep = Annotated[AsyncSession, Depends(get_session)]

NAMES = {
    EXPORT: "Exporting activity",
    RETENTION: "Activity retention",
    STREAM: "The live activity stream",
}


class DestinationOut(BaseModel):
    on: bool
    # paused: switched on, but the license does not include it.
    state: Literal["off", "paused", "waiting", "delivering", "failing"]
    last_delivered: datetime | None = None
    behind: int = 0  # events that have not arrived yet
    behind_since: datetime | None = None
    error: str | None = None
    failing_since: datetime | None = None


class StreamOut(BaseModel):
    licensed: bool
    host: str | None  # the address is write-only: it can hold a key
    secret_set: bool
    format: stream.Format = "kubeiq"
    webhook: DestinationOut
    log: DestinationOut


class RetentionOut(BaseModel):
    licensed: bool
    days: int | None


class ActivityOut(BaseModel):
    can_export: bool
    retention: RetentionOut
    stream: StreamOut


class StreamIn(BaseModel):
    """An address or secret that is left out keeps the saved one."""

    webhook: bool
    log: bool
    # None keeps the saved one. "otlp": each event as an OpenTelemetry log request.
    format: stream.Format | None = None
    url: SecretStr | None = Field(default=None, max_length=2048)
    secret: SecretStr | None = Field(default=None, min_length=16, max_length=256)


class TestOut(BaseModel):
    ok: bool
    error: str | None = None


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


Moment = Annotated[datetime, AfterValidator(_aware)]


def _need(feature: str) -> None:
    if not plan.has_feature(feature):
        raise HTTPException(
            status.HTTP_402_PAYMENT_REQUIRED,
            f"{NAMES[feature]} is not in the {plan.plan_name()} plan. {plan.upgrade_hint()}",
        )


def _refuse(why: str) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, why)


async def _destination(
    session: AsyncSession, config: stream.Config, to: stream.Destination
) -> DestinationOut:
    at = await stream.place(session, to)
    if not getattr(config, to) or at is None:
        return DestinationOut(on=False, state="off", last_delivered=at and at.delivered_at)
    count, oldest = await stream.behind(session, at)
    state: Literal["paused", "waiting", "delivering", "failing"]
    if not plan.has_feature(STREAM):
        state = "paused"
    elif at.error:
        state = "failing"
    else:
        state = "delivering" if at.delivered_at else "waiting"
    return DestinationOut(
        on=True,
        state=state,
        last_delivered=at.delivered_at,
        behind=count,
        behind_since=oldest,
        error=at.error,
        failing_since=at.failing_since,
    )


async def _view(session: AsyncSession) -> ActivityOut:
    config = await stream.load(session)
    return ActivityOut(
        can_export=plan.has_feature(EXPORT),
        retention=RetentionOut(
            licensed=plan.has_feature(RETENTION), days=(await retention.load(session)).days
        ),
        stream=StreamOut(
            licensed=plan.has_feature(STREAM),
            host=config.host,
            secret_set=config.secret is not None,
            format=config.format,
            webhook=await _destination(session, config, "webhook"),
            log=await _destination(session, config, "log"),
        ),
    )


def _range(since: datetime | None, until: datetime | None) -> str:
    def text(value: datetime) -> str:
        return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")

    if since and until:
        return f"{text(since)} to {text(until)}"
    return f"since {text(since)}" if since else f"until {text(until)}" if until else "all of it"


def build_router(streaming: stream.Stream, cleaning: Loop) -> APIRouter:
    router = APIRouter(tags=["settings"])

    @router.get("/audit/export")
    async def export_activity(
        admin: AdminUser,
        session: SessionDep,
        kind: Annotated[export.Format, Query(alias="format")] = "csv",
        since: Moment | None = None,
        until: Moment | None = None,
        username: str | None = None,
        action: str | None = None,
        cluster_id: str | None = None,
        q: Annotated[str | None, Query(max_length=200)] = None,
    ) -> StreamingResponse:
        """The activity log as a file, newest first, with the filters of ``/audit/search``."""
        _need(EXPORT)
        if since and until and since >= until:
            raise _refuse("The end must be after the start")
        conditions = [
            *audit.audit_filters(username, action, None, cluster_id, q),
            *export.between(since, until),
            # What happens from here on, this export included, is not in the file.
            AuditEvent.id <= await newest_id(session),
        ]
        total = await session.scalar(
            select(func.count()).select_from(AuditEvent).where(*conditions)
        )
        filters = {"user": username, "action": action, "cluster": cluster_id, "text": q}
        used = [f"{name} {value}" for name, value in filters.items() if value]
        name = {"csv": "CSV", "jsonl": "JSON Lines", "otlp": "OpenTelemetry logs"}[kind]
        await audit.record(
            session,
            admin.username,
            "settings.activity.export",
            detail=", ".join([f"{total} events as {name}", _range(since, until), *used]),
        )
        ending = "otlp.jsonl" if kind == "otlp" else kind
        return StreamingResponse(
            export.lines(conditions, kind),
            media_type="text/csv" if kind == "csv" else "application/x-ndjson",
            headers={
                "Content-Disposition": "attachment; "
                f'filename="kubeiq-activity-{datetime.now(UTC):%Y%m%d-%H%M%S}.{ending}"',
                "Cache-Control": "no-store",
            },
        )

    @router.get("/settings/activity", response_model=ActivityOut)
    async def get_activity(session: SessionDep, admin: AdminUser) -> ActivityOut:
        return await _view(session)

    @router.put("/settings/activity/retention", response_model=ActivityOut)
    async def put_retention(
        body: retention.Retention, session: SessionDep, admin: AdminUser
    ) -> ActivityOut:
        _need(RETENTION)
        before = await retention.load(session)
        if body != before:
            # Recorded first: there is no moment in which events go without a trace of why.
            await audit.record(
                session,
                admin.username,
                "settings.activity.retention",
                detail=f"{_days(before.days)} to {_days(body.days)}",
            )
            await repository.put_value(session, retention.KEY, body.model_dump())
            cleaning.wake()
        return await _view(session)

    @router.put("/settings/activity/stream", response_model=ActivityOut)
    async def put_stream(body: StreamIn, session: SessionDep, admin: AdminUser) -> ActivityOut:
        _need(STREAM)
        config = await stream.load(session)
        if body.url:
            url = body.url.get_secret_value().strip()
            try:
                await asyncio.to_thread(webhook.checked, url)
            except SendError as exc:
                raise _refuse(str(exc)) from exc
            config.url, config.host = encrypt(url), urlsplit(url).hostname
        if body.secret:
            config.secret = encrypt(body.secret.get_secret_value())
        if body.webhook and not (config.url and config.secret):
            raise _refuse("Fill in the address and the signing secret")
        config.webhook, config.log = body.webhook, body.log
        if body.format:
            config.format = body.format
        await stream.save(session, config)
        to = [f"to {config.host}"] * config.webhook + ["to the app's log"] * config.log
        await audit.record(
            session,
            admin.username,
            "settings.activity.stream",
            target=config.host,
            detail=" and ".join(to) or "off",
        )
        streaming.wake()
        cleaning.wake()  # events that waited for the stream may go now
        return await _view(session)

    @router.delete("/settings/activity/stream/webhook", response_model=ActivityOut)
    async def delete_receiver(session: SessionDep, admin: AdminUser) -> ActivityOut:
        """Forget the address, the secret and how far it was."""
        config = await stream.load(session)
        if not config.url and not config.secret:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no receiver to remove")
        await stream.forget_receiver(session)
        await audit.record(
            session,
            admin.username,
            "settings.activity.stream",
            target=config.host,
            detail="receiver removed",
        )
        streaming.wake()
        cleaning.wake()
        return await _view(session)

    @router.post("/settings/activity/stream/test", response_model=TestOut)
    async def test_stream(session: SessionDep, admin: AdminUser) -> TestOut:
        """Send one example event to the saved receiver, now."""
        _need(STREAM)
        config = await stream.load(session)
        if not config.url or not config.secret:
            raise _refuse("Save the address and the signing secret first")
        await session.commit()  # hold no transaction while waiting for the receiver
        error = await streaming.deliver("webhook", config, stream.example())
        if error is None:
            streaming.wake()  # it works again: do not wait for the next try
        return TestOut(ok=error is None, error=error)

    return router


def _days(days: int | None) -> str:
    return f"{days} days" if days else "for ever"
