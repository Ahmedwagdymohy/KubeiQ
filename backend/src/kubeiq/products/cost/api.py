"""Cluster Cost API (ADR 0060). Every number is an estimate, and says what it rests on."""

from collections.abc import Awaitable
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import membership
from kubeiq.auth import repository as audit
from kubeiq.auth.changes import allow_change, production_name
from kubeiq.auth.deps import AdminUser, CurrentUser, Principal, check
from kubeiq.clusters.base import ClusterNotFoundError
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.registry import ClusterRegistry, get_registry
from kubeiq.db.models import CostSleep
from kubeiq.db.session import get_session
from kubeiq.products.cost import (
    advisor,
    apply,
    budgets,
    gpu,
    lease,
    prices,
    report,
    rightsize,
    service,
    sleep,
    sources,
    trend,
    waste,
)
from kubeiq.products.cost.models import Fleet, Group, PricesOut, Report, Trend
from kubeiq.products.cost.prices import MAX_TABLE_BYTES, PriceSheet, TableError
from kubeiq.settings.service import changes_enabled

router = APIRouter(prefix="/cost", tags=["cost"])

Session = Annotated[AsyncSession, Depends(get_session)]
Registry = Annotated[ClusterRegistry, Depends(get_registry)]
ClusterId = Annotated[str, Query(min_length=1, max_length=512)]
_LABEL = r"^[A-Za-z0-9]([A-Za-z0-9._/-]{0,251}[A-Za-z0-9])?$"


def scope(user: Principal, cluster_id: str) -> set[str] | None:
    """The namespaces this reader may see cost for; None is the whole cluster. 403 for nobody."""
    namespaces = user.access.namespaces(cluster_id)
    if namespaces is None:
        check(user, "read", cluster_id, None)
        return None
    if not namespaces:
        check(user, "read", cluster_id, None)  # raises: no access at all
    return namespaces


async def seen(session: AsyncSession, registry: ClusterRegistry, cluster_id: str) -> service.Seen:
    try:
        return await service.see(session, registry, cluster_id)
    except ClusterNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TimeoutError:
        raise HTTPException(status_code=504, detail="The cluster did not answer in time") from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=describe_error(exc)) from exc


@router.get("/report", response_model=Report)
async def get_report(
    session: Session,
    registry: Registry,
    user: CurrentUser,
    cluster_id: ClusterId,
    group: Group = "namespace",
    label: Annotated[str | None, Query(max_length=253, pattern=_LABEL)] = None,
) -> Report:
    """What the cluster costs a month as it runs now, by namespace, workload, label or node."""
    namespaces = scope(user, cluster_id)
    if group == "label" and not label:
        raise HTTPException(status_code=422, detail="Choose a label to group by")
    if group == "node" and namespaces is not None:
        raise HTTPException(status_code=403, detail="Nodes are shown to people who see the cluster")
    found = await seen(session, registry, cluster_id)
    built = report.build(
        cluster_id,
        found.priced,
        group,
        found.table.updated,
        namespaces,
        label,
        found.storage_basis,
    )
    built.opencost = found.open_cost
    built.source = "opencost" if found.open_cost.used else "kubeiq"
    if not user.is_admin:
        built.opencost = built.opencost.model_copy(update={"grant": None, "suggested": []})
    return built


@router.get("/labels", response_model=list[str])
async def get_labels(
    session: Session, registry: Registry, user: CurrentUser, cluster_id: ClusterId
) -> list[str]:
    """Label keys on the pods in view, most used first: what the page offers to group by."""
    namespaces = scope(user, cluster_id)
    found = await seen(session, registry, cluster_id)
    counts: dict[str, int] = {}
    for pod in found.priced.pods:
        if namespaces is None or pod.namespace in namespaces:
            for key in pod.labels:
                counts[key] = counts.get(key, 0) + 1
    noise = ("pod-template-hash", "controller-revision-hash", "pod-template-generation")
    keys = [k for k in counts if k not in noise and not k.startswith("batch.kubernetes.io/")]
    return sorted(keys, key=lambda k: (-counts[k], k))[:50]


@router.get("/fleet", response_model=Fleet)
async def get_fleet(session: Session, registry: Registry, user: CurrentUser) -> Fleet:
    """Every cluster the reader sees whole, with its monthly run-rate."""
    allowed = user.access.clusters()
    ids = [
        c.id
        for c in registry.list_clusters()
        if (allowed is None or c.id in allowed)
        and not c.login
        and user.access.can("read", c.id, None)
    ]
    hidden = await membership.hidden(session)
    return await service.fleet(session, registry, [i for i in ids if i not in hidden])


@router.get("/trend", response_model=Trend)
async def get_trend(
    session: Session,
    user: CurrentUser,
    cluster_id: ClusterId,
    days: Annotated[int, Query(ge=1, le=400)] = 30,
) -> Trend:
    """What each of the last days cost, from the samples KubeiQ took."""
    namespaces = scope(user, cluster_id)
    sheet = await prices.sheet(session)
    return Trend(
        currency=sheet.currency,
        points=await trend.points(session, cluster_id, days, namespaces, sheet.currency),
    )


async def sized(
    session: AsyncSession, registry: ClusterRegistry, cluster_id: str, days: int = 14
) -> tuple[service.Seen, service.Sized]:
    try:
        return await service.size(session, registry, cluster_id, days)
    except ClusterNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TimeoutError:
        raise HTTPException(status_code=504, detail="The cluster did not answer in time") from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=describe_error(exc)) from exc


@router.get("/savings", response_model=waste.Savings)
async def get_savings(
    session: Session, registry: Registry, user: CurrentUser, cluster_id: ClusterId
) -> waste.Savings:
    """What costs money and does nothing, each with its evidence, and what ending it would save."""
    namespaces = scope(user, cluster_id)
    found, work = await sized(session, registry, cluster_id)
    return waste.summarize(cluster_id, found.priced, work.findings, namespaces, work.hours)


async def _read[T](work: Awaitable[T]) -> T:
    try:
        return await work
    except ClusterNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TimeoutError:
        raise HTTPException(status_code=504, detail="The cluster did not answer in time") from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=describe_error(exc)) from exc


@router.get("/gpu", response_model=gpu.GpuReport)
async def get_gpu(
    session: Session, registry: Registry, user: CurrentUser, cluster_id: ClusterId
) -> gpu.GpuReport:
    """The cluster's GPUs: who holds them, what that costs, what waits for one, and how busy
    they are when the DCGM exporter can be read. Someone with some namespaces sees the workloads
    of those and no nodes."""
    namespaces = scope(user, cluster_id)
    found = await _read(service.gpus(session, registry, cluster_id))
    if namespaces is None:
        return found
    mine = [w for w in found.workloads if w.namespace in namespaces]
    return found.model_copy(
        update={
            "nodes": [],
            "workloads": mine,
            "waiting": [w for w in found.waiting if w.namespace in namespaces],
            "idle_monthly": sum(w.monthly for w in mine if "idle" in w.flags),
            "dcgm": found.dcgm.model_copy(update={"grant": None, "suggested": []}),
        }
    )


@router.get("/autoscaling", response_model=advisor.Autoscaling)
async def get_autoscaling(
    session: Session, registry: Registry, user: CurrentUser, cluster_id: ClusterId
) -> advisor.Autoscaling:
    """What keeps the autoscaler from removing nodes, naming the object each time. It is about
    the whole cluster, so it needs access to all of it."""
    check(user, "read", cluster_id, None)
    if scope(user, cluster_id) is not None:
        raise HTTPException(
            status_code=403, detail="This needs access to every namespace of the cluster"
        )
    return await _read(service.autoscaling(session, registry, cluster_id))


@router.get("/rightsizing", response_model=rightsize.RightSizing)
async def get_rightsizing(
    session: Session, registry: Registry, user: CurrentUser, cluster_id: ClusterId
) -> rightsize.RightSizing:
    """The request each container should have, with what was measured and what to watch for."""
    namespaces = scope(user, cluster_id)
    found, work = await sized(session, registry, cluster_id)
    return rightsize.summarize(
        cluster_id, found.priced, work.recommendations, work.source, work.hours, namespaces
    )


@router.post("/rightsizing/review", response_model=apply.Review)
async def review_rightsizing(
    body: apply.ReviewIn, session: Session, registry: Registry, user: CurrentUser
) -> apply.Review:
    """Plan a workload's recommendation on the live object and have the cluster try it. Changes
    nothing. The values are the server's own: the browser only names the workload."""
    check(user, "read", body.cluster_id, body.namespace)
    found, work = await sized(session, registry, body.cluster_id)
    key = (body.namespace, body.kind, body.name)
    recs = [r for r in work.recommendations if (r.namespace, r.kind, r.name) == key]
    return await apply.review(session, registry, user, body, recs, found.priced.currency)


@router.post("/changes/{change_id}/apply", response_model=apply.Entry)
async def apply_change(
    change_id: str, body: apply.ApplyIn, session: Session, registry: Registry, user: CurrentUser
) -> apply.Entry:
    """Make the reviewed change. KubeiQ then watches the workload and takes the change back if
    its new pods are killed for memory, keep restarting or do not fit on a node."""
    done = await apply.apply(session, registry, user, change_id, body)
    service.forget_cache()
    return done


@router.post("/changes/{change_id}/undo", response_model=apply.Entry)
async def undo_change(
    change_id: str, body: apply.ConfirmIn, session: Session, registry: Registry, user: CurrentUser
) -> apply.Entry:
    done = await apply.undo(session, registry, user, change_id, body.confirm)
    service.forget_cache()
    return done


@router.get("/ledger", response_model=apply.Ledger)
async def get_ledger(
    session: Session, registry: Registry, user: CurrentUser, cluster_id: ClusterId
) -> apply.Ledger:
    """Every right-sizing change KubeiQ made here, how it ended and what it saved so far."""
    namespaces = scope(user, cluster_id)
    currency = (await prices.sheet(session)).currency
    found = await apply.ledger(session, cluster_id, namespaces, currency)
    found.confirm_name = await production_name(session, registry, cluster_id)
    return found


def _may_see(namespaces: set[str] | None, namespace: str | None) -> bool:
    return namespaces is None or (namespace is not None and namespace in namespaces)


async def _schedule(
    session: AsyncSession, registry: ClusterRegistry, row: CostSleep
) -> sleep.Schedule:
    """One schedule as it stands. The cluster not answering leaves the money at zero."""
    try:
        priced = (await service.see(session, registry, row.cluster_id)).priced
        # Only what would sleep: its Deployments' and StatefulSets' pods, not the volumes and
        # load balancers that keep costing.
        hourly = sum(sleep.costs(priced, row.namespace).values())
    except Exception:
        hourly = 0.0
    why = await sleep.paused(session, registry, row.cluster_id) if row.enabled else None
    return sleep.schedule(row, hourly, why, datetime.now(UTC))


@router.get("/sleep", response_model=sleep.Schedules)
async def get_sleep(
    session: Session, registry: Registry, user: CurrentUser, cluster_id: ClusterId
) -> sleep.Schedules:
    """The sleep schedules of a cluster (ADR 0065). Someone with some namespaces sees those."""
    namespaces = scope(user, cluster_id)
    found = [r for r in await sleep.rows(session, cluster_id) if _may_see(namespaces, r.namespace)]
    return sleep.Schedules(
        cluster_id=cluster_id,
        production=await production_name(session, registry, cluster_id) is not None,
        changes=await changes_enabled(session),
        schedules=[await _schedule(session, registry, row) for row in found],
    )


@router.post("/sleep", response_model=sleep.Schedule, status_code=201)
async def add_sleep(
    body: sleep.ScheduleIn, session: Session, registry: Registry, user: CurrentUser
) -> sleep.Schedule:
    """Set when a namespace is awake. KubeiQ scales its Deployments and StatefulSets to zero
    outside those hours. Never on a production cluster."""
    target = f"namespace/{body.namespace}"
    await allow_change(
        session,
        registry,
        user,
        body.cluster_id,
        body.namespace,
        None,
        sleep.SET,
        target,
        permission="scale",
        ask_name=False,
    )
    sleep.allowed(body, await production_name(session, registry, body.cluster_id) is not None)
    found = await seen(session, registry, body.cluster_id)
    row = await sleep.create(session, body, found.priced.currency, user.username)
    await audit.record(
        session,
        user.username,
        sleep.SET,
        target=target,
        cluster_id=body.cluster_id,
        namespace=body.namespace,
        detail=f"Sleep schedule set: awake {sleep.hours(row)}",
    )
    return await _schedule(session, registry, row)


@router.post("/sleep/preview", response_model=sleep.Preview)
async def preview_sleep(
    body: sleep.ScheduleIn, session: Session, registry: Registry, user: CurrentUser
) -> sleep.Preview:
    """What a schedule would scale down and when, read from the cluster now. Changes nothing:
    the page shows it for the person to confirm before the schedule is saved (ADR 0009)."""
    check(user, "read", body.cluster_id, body.namespace)
    sleep.allowed(body, await production_name(session, registry, body.cluster_id) is not None)
    found = await seen(session, registry, body.cluster_id)
    return await _read(
        sleep.preview(registry.api_client(body.cluster_id), body, found.priced, datetime.now(UTC))
    )


@router.put("/sleep/{schedule_id}", response_model=sleep.Schedule)
async def change_sleep(
    schedule_id: str,
    body: sleep.ScheduleIn,
    session: Session,
    registry: Registry,
    user: CurrentUser,
) -> sleep.Schedule:
    """Change the hours, or turn the schedule off. Turned off, the namespace is woken."""
    row = await sleep.row_of(session, schedule_id)
    target = f"namespace/{row.namespace}"
    await allow_change(
        session,
        registry,
        user,
        row.cluster_id,
        row.namespace,
        None,
        sleep.SET,
        target,
        permission="scale",
        ask_name=False,
    )
    if body.cluster_id != row.cluster_id or body.namespace != row.namespace:
        raise HTTPException(status_code=422, detail="A schedule stays with its namespace")
    row.days, row.wake_at, row.sleep_at = body.days, body.wake_at, body.sleep_at
    row.timezone, row.enabled = body.timezone, body.enabled
    await session.commit()
    await audit.record(
        session,
        user.username,
        sleep.SET,
        target=target,
        cluster_id=row.cluster_id,
        namespace=row.namespace,
        detail=f"Sleep schedule {'changed' if row.enabled else 'turned off'}: "
        f"awake {sleep.hours(row)}",
    )
    await _settle(session, registry, row, user.username)
    return await _schedule(session, registry, row)


async def _settle(
    session: AsyncSession, registry: ClusterRegistry, row: CostSleep, by: str
) -> None:
    """Act on the schedule now, and say so when the cluster would not."""
    try:
        await sleep.act(session, registry, row, datetime.now(UTC), by)
    except lease.BusyError:
        raise HTTPException(
            status_code=409,
            detail="KubeiQ is changing this namespace right now. Try again in a moment",
        ) from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=describe_error(exc)) from exc
    service.forget_cluster(row.cluster_id)


@router.post("/sleep/{schedule_id}/wake", response_model=sleep.Schedule)
async def wake_sleep(
    schedule_id: str, body: sleep.WakeIn, session: Session, registry: Registry, user: CurrentUser
) -> sleep.Schedule:
    """Wake the namespace now and keep it awake for some hours, whatever the schedule says."""
    row = await sleep.row_of(session, schedule_id)
    await allow_change(
        session,
        registry,
        user,
        row.cluster_id,
        row.namespace,
        None,
        sleep.WAKE,
        f"namespace/{row.namespace}",
        permission="scale",
        ask_name=False,
    )
    row.awake_until = datetime.now(UTC) + timedelta(hours=body.hours)
    await session.commit()
    await _settle(session, registry, row, user.username)
    if row.held:
        raise HTTPException(status_code=409, detail=row.last_error or "Some workloads did not wake")
    return await _schedule(session, registry, row)


@router.delete("/sleep/{schedule_id}", status_code=204)
async def remove_sleep(
    schedule_id: str, session: Session, registry: Registry, user: CurrentUser
) -> None:
    """Remove the schedule. A sleeping namespace is woken first, and the schedule stays if that
    fails: KubeiQ never forgets what it scaled down."""
    row = await sleep.row_of(session, schedule_id)
    target = f"namespace/{row.namespace}"
    await allow_change(
        session,
        registry,
        user,
        row.cluster_id,
        row.namespace,
        None,
        sleep.SET,
        target,
        permission="scale",
        ask_name=False,
    )
    row.enabled = False
    await session.commit()
    await _settle(session, registry, row, user.username)
    if row.held:
        raise HTTPException(
            status_code=409,
            detail=row.last_error or "The namespace could not be woken, so the schedule stays",
        )
    await session.delete(row)
    await session.commit()
    await audit.record(
        session,
        user.username,
        sleep.SET,
        target=target,
        cluster_id=row.cluster_id,
        namespace=row.namespace,
        detail="Sleep schedule removed",
    )


@router.get("/budgets", response_model=list[budgets.Budget])
async def get_budgets(
    session: Session, registry: Registry, user: CurrentUser, cluster_id: ClusterId
) -> list[budgets.Budget]:
    """The budgets of a cluster and where each stands this month. Someone with some namespaces
    sees the budgets of those."""
    namespaces = scope(user, cluster_id)
    found = await seen(session, registry, cluster_id)
    standing = await budgets.standing(session, cluster_id, found.priced)
    return [b for b in standing if _may_see(namespaces, b.namespace)]


@router.post("/budgets", response_model=budgets.Budget, status_code=201)
async def add_budget(
    body: budgets.BudgetIn, session: Session, registry: Registry, admin: AdminUser
) -> budgets.Budget:
    found = await seen(session, registry, body.cluster_id)
    if len(await budgets.rows(session)) >= budgets.MAX_BUDGETS:
        raise HTTPException(status_code=409, detail="Remove a budget before adding another")
    row = await budgets.create(session, body, found.priced.currency, admin.username)
    where = f"{body.cluster_id}/{body.namespace}" if body.namespace else body.cluster_id
    await audit.record(
        session,
        admin.username,
        "cost.budget",
        cluster_id=body.cluster_id,
        detail=f"Budget {row.name} added: {row.monthly:g} {row.currency} a month for {where}",
    )
    standing = await budgets.standing(session, body.cluster_id, found.priced)
    return next(b for b in standing if b.id == row.id)


@router.delete("/budgets/{budget_id}", status_code=204)
async def remove_budget(budget_id: str, session: Session, admin: AdminUser) -> None:
    row = next((r for r in await budgets.rows(session) if r.id == budget_id), None)
    if row is None:
        raise HTTPException(status_code=404, detail="No such budget")
    await session.delete(row)
    await session.commit()
    await audit.record(
        session,
        admin.username,
        "cost.budget",
        cluster_id=row.cluster_id,
        detail=f"Budget {row.name} removed",
    )


@router.get("/alerts", response_model=budgets.AlertSettings)
async def get_alerts(session: Session, _user: CurrentUser) -> budgets.AlertSettings:
    """When a rise in cost counts as an anomaly, and when the weekly digest goes out."""
    return await budgets.settings(session)


@router.put("/alerts", response_model=budgets.AlertSettings)
async def put_alerts(
    body: budgets.AlertSettings, session: Session, admin: AdminUser
) -> budgets.AlertSettings:
    await budgets.save_settings(session, body)
    await audit.record(
        session,
        admin.username,
        "cost.alerts",
        detail=f"Cost alerts saved: {body.anomaly_percent:g}% and {body.anomaly_min_daily:g} a day",
    )
    return body


async def _prices(session: AsyncSession) -> PricesOut:
    table = await prices.table(session)
    return PricesOut(
        sheet=await prices.sheet(session), table=table.info(), shipped=prices.shipped().info()
    )


@router.get("/prices", response_model=PricesOut)
async def get_prices(session: Session, admin: AdminUser) -> PricesOut:
    """The price sheet holds what the company negotiated with its cloud: for admins only. Every
    other page shows the result, and which kind of price it rests on."""
    return await _prices(session)


@router.get("/sources", response_model=sources.Sources)
async def get_sources(session: Session, admin: AdminUser, cluster_id: ClusterId) -> sources.Sources:
    """The services in this cluster an admin said KubeiQ may read prices and GPU use from."""
    return await sources.of(session, cluster_id)


@router.put("/sources", response_model=sources.Sources)
async def put_sources(
    body: sources.SourcesIn, session: Session, registry: Registry, admin: AdminUser
) -> sources.Sources:
    """Confirm, or take back, the OpenCost Service and the GPU exporter's namespace of one
    cluster. Until an admin does, KubeiQ only shows what it found and reads none of it."""
    try:
        registry.api_client(body.cluster_id)
    except ClusterNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    value = sources.Sources(opencost=body.opencost, dcgm_namespace=body.dcgm_namespace)
    await sources.save(session, body.cluster_id, value)
    service.forget_cluster(body.cluster_id)
    said = (
        f"OpenCost: {value.opencost.namespace}/{value.opencost.name}:{value.opencost.port}"
        if value.opencost
        else "OpenCost: none"
    )
    await audit.record(
        session,
        admin.username,
        "cost.sources",
        cluster_id=body.cluster_id,
        detail=f"{said}. GPU exporter namespace: {value.dcgm_namespace or 'none'}",
    )
    return value


@router.put("/prices", response_model=PricesOut)
async def put_prices(body: PriceSheet, session: Session, admin: AdminUser) -> PricesOut:
    """Save the price sheet. Every number on every page follows it from now on."""
    await prices.save_sheet(session, body)
    service.forget_cache()
    await audit.record(
        session,
        admin.username,
        "cost.prices",
        detail=f"Prices saved: {body.mode}, {body.currency}",
    )
    return await _prices(session)


@router.post("/prices/table", response_model=PricesOut)
async def load_table(request: Request, session: Session, admin: AdminUser) -> PricesOut:
    """Load a newer public price table (made by ``tools/update_cost_prices.py``): the file is the
    request's body."""
    data = b""
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_TABLE_BYTES:
            raise HTTPException(status_code=413, detail="This price table is too large")
    try:
        loaded = await prices.load_table(session, data)
    except TableError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    service.forget_cache()
    await audit.record(
        session, admin.username, "cost.prices", detail=f"Price table of {loaded.updated} loaded"
    )
    return await _prices(session)


@router.delete("/prices/table", response_model=PricesOut)
async def forget_table(session: Session, admin: AdminUser) -> PricesOut:
    """Back to the price table this version of KubeiQ shipped with."""
    await prices.forget_table(session)
    service.forget_cache()
    await audit.record(
        session, admin.username, "cost.prices", detail="Shipped price table restored"
    )
    return await _prices(session)
