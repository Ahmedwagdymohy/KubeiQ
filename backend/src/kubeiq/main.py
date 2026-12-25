"""FastAPI application factory."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from loguru import logger

from kubeiq import __version__
from kubeiq.api import health
from kubeiq.api.v1.router import router as v1_router
from kubeiq.auth import plan, providers
from kubeiq.auth.deps import current_principal
from kubeiq.auth.master import master_key
from kubeiq.clusters.registry import get_registry
from kubeiq.core import manifest_checks
from kubeiq.core.config import Settings, get_settings
from kubeiq.core.extensions import Extensions, load_extensions
from kubeiq.core.logging import setup_logging
from kubeiq.db.migrate import upgrade_database
from kubeiq.db.session import get_sessionmaker
from kubeiq.fixes import service as fixes
from kubeiq.fixes.verify import checker
from kubeiq.intake.engine import Intake
from kubeiq.investigations import repository
from kubeiq.investigations.runner import get_runner
from kubeiq.mcp.server import create_manager
from kubeiq.notifications import engine as alerts
from kubeiq.products.security import manifests
from kubeiq.products.security import schedule as security_schedule
from kubeiq.products.security import service as security
from kubeiq.settings.service import (
    refresh_clouds_forever,
    sync_clouds,
    sync_token_clusters,
    sync_uploaded_clusters,
)
from kubeiq.sharing import service as sharing
from kubeiq.usage.history import sample_forever
from kubeiq.watch import engine as watch

EXTENSION_STOP_SECONDS = 5


async def invalid_request(_: Request, exc: Exception) -> JSONResponse:
    """FastAPI's 422, without repeating what was sent: that can hold a password or a key."""
    found = exc.errors() if isinstance(exc, RequestValidationError) else []
    errors = [{k: e[k] for k in ("type", "loc", "msg")} for e in found]
    return JSONResponse({"detail": errors}, status_code=422)


def create_app(settings: Settings | None = None, extensions: Extensions | None = None) -> FastAPI:
    settings = settings or get_settings()
    extensions = load_extensions() if extensions is None else extensions
    plan.use(extensions.plan_source)
    manifest_checks.use(manifests.check_edit)
    providers.use(extensions.sign_in)
    setup_logging(settings.log_level, settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logger.info("KubeiQ {} starting (env={})", __version__, settings.env)
        await upgrade_database()
        master_key()  # created and announced on first start
        async with get_sessionmaker()() as session:
            await plan.load(session)
            interrupted = await repository.fail_interrupted(session)
            resumed = await repository.requeue_interrupted(session)
            await security.sweep(session)
            await fixes.fail_interrupted(session)
            await sharing.forget_expired(session)
            await sync_uploaded_clusters(session)
            await sync_clouds(session)
            await sync_token_clusters(session)
        if interrupted:
            logger.warning("Marked {} interrupted investigation(s) as failed", interrupted)
        for investigation in resumed:
            logger.info("Starting interrupted investigation {} again", investigation.id)
            get_runner().start(investigation)
        tasks = [asyncio.create_task(refresh_clouds_forever())]
        if settings.usage_sample_seconds > 0:
            tasks.append(
                asyncio.create_task(sample_forever(get_registry(), settings.usage_sample_seconds))
            )
        if settings.alert_seconds > 0:
            tasks.append(
                asyncio.create_task(alerts.run_forever(get_registry(), settings.alert_seconds))
            )
        if settings.watch:
            tasks.append(asyncio.create_task(watch.run_forever(get_registry())))
        if settings.security_schedule:
            tasks.append(asyncio.create_task(security_schedule.run_forever(get_registry())))
        extra = [asyncio.create_task(run()) for run in extensions.tasks]
        # Before the resumed investigations end, so none of them ends unheard.
        app.state.intake = Intake(get_registry(), get_runner())
        await app.state.intake.start()
        app.state.mcp = create_manager()
        async with app.state.mcp.run():
            yield
        logger.info("KubeiQ shutting down")
        for task in tasks + extra:
            task.cancel()
        await security.shutdown()
        if extra:  # they may finish what they are in the middle of
            await asyncio.wait(extra, timeout=EXTENSION_STOP_SECONDS)
        await checker.shutdown()
        await app.state.intake.shutdown()
        await get_runner().shutdown()

    app = FastAPI(title="KubeiQ", version=__version__, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_exception_handler(RequestValidationError, invalid_request)
    app.include_router(health.router)
    app.include_router(v1_router)
    for router in extensions.public_routers:
        app.include_router(router, prefix="/api/v1")
    for router in extensions.routers:
        app.include_router(router, prefix="/api/v1", dependencies=[Depends(current_principal)])
    return app


app = create_app()
