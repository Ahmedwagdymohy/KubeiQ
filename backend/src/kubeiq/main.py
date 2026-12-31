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
from kubeiq.api.null_origin import NullOriginMiddleware
from kubeiq.api.v1 import oauth
from kubeiq.api.v1.router import create_router
from kubeiq.auth import plan, providers
from kubeiq.auth.deps import current_principal
from kubeiq.auth.master import master_key
from kubeiq.autofix import engine as autofix
from kubeiq.clusters.registry import get_registry
from kubeiq.core import manifest_checks, products
from kubeiq.core.config import Settings, get_settings
from kubeiq.core.extensions import Extensions, load_extensions
from kubeiq.core.logging import setup_logging
from kubeiq.db.migrate import upgrade_database
from kubeiq.db.session import get_sessionmaker
from kubeiq.detectors import packs as detector_packs
from kubeiq.fixes import service as fixes
from kubeiq.fixes.verify import checker
from kubeiq.intake.engine import Intake
from kubeiq.investigations import repository
from kubeiq.investigations.runner import get_runner
from kubeiq.mcp.server import create_manager
from kubeiq.mcp.tools import TOOLS
from kubeiq.notifications import engine as alerts
from kubeiq.products import registry as product_registry
from kubeiq.products.security import manifests
from kubeiq.settings import crypto
from kubeiq.settings.service import (
    refresh_clouds_forever,
    sync_clouds,
    sync_token_clusters,
    sync_uploaded_clusters,
)
from kubeiq.sharing import service as sharing
from kubeiq.tunnel import service as agents
from kubeiq.tunnel.hub import get_hub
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
    on = product_registry.select(settings.products)
    products.use(
        [p.id for p in on],
        [p.forget_clusters for p in product_registry.PRODUCTS if p.forget_clusters],
        [p.held for p in product_registry.PRODUCTS if p.held],
        [p.release for p in product_registry.PRODUCTS if p.release],
    )
    manifest_checks.use(manifests.check_edit if products.is_on("security") else None)
    providers.use(extensions.sign_in)
    setup_logging(settings.log_level, settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logger.info("KubeiQ {} starting (env={})", __version__, settings.env)
        if len(on) < len(product_registry.PRODUCTS):
            logger.info("Products turned on: {}", ", ".join(p.name for p in on))
        doctor = products.is_on("doctor")
        await upgrade_database()
        master_key()  # created and announced on first start
        crypto.prepare()
        async with get_sessionmaker()() as session:
            await plan.load(session)
            # Without Cluster Doctor nobody could open the result of one that starts again.
            interrupted = await repository.fail_interrupted(session, resume=doctor)
            resumed = await repository.requeue_interrupted(session) if doctor else []
            for product in on:
                if product.prepare:
                    await product.prepare(session)
            for product in product_registry.PRODUCTS:
                if product not in on and product.when_off:
                    await product.when_off(session)
            await fixes.fail_interrupted(session)
            unchecked = await autofix.interrupted(session)
            await sharing.forget_expired(session)
            await sync_uploaded_clusters(session)
            await sync_clouds(session)
            await sync_token_clusters(session)
            await agents.sync(session)
        detector_packs.active()  # read and checked now, so a mistake shows in the start log
        await get_hub().start()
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
        if unchecked:  # a restart never leaves an automatic change nobody checked (ADR 0070)
            autofix.runner.start_resume(get_registry())
        for product in on:
            tasks += [asyncio.create_task(loop) for loop in product.background(settings)]
        extra = [asyncio.create_task(run()) for run in extensions.tasks]
        # Before the resumed investigations end, so none of them ends unheard.
        app.state.intake = Intake(get_registry(), get_runner())
        await app.state.intake.start()
        app.state.mcp_tools = [*TOOLS, *(tool for p in on for tool in p.tools)]
        app.state.mcp = create_manager(app.state.mcp_tools)
        async with app.state.mcp.run():
            yield
        logger.info("KubeiQ shutting down")
        for task in tasks + extra:
            task.cancel()
        for product in on:
            if product.shutdown:
                await product.shutdown()
        if extra:  # they may finish what they are in the middle of
            await asyncio.wait(extra, timeout=EXTENSION_STOP_SECONDS)
        await autofix.runner.shutdown()
        await checker.shutdown()
        await app.state.intake.shutdown()
        await get_hub().stop()
        await get_runner().shutdown()

    app = FastAPI(title="KubeiQ", version=__version__, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    if settings.headlamp_desktop:
        app.add_middleware(NullOriginMiddleware)
    app.add_exception_handler(RequestValidationError, invalid_request)
    app.include_router(health.router)
    app.include_router(oauth.well_known)
    app.include_router(create_router(on))
    for router in extensions.public_routers:
        app.include_router(router, prefix="/api/v1")
    for router in extensions.routers:
        app.include_router(router, prefix="/api/v1", dependencies=[Depends(current_principal)])
    return app


app = create_app()
