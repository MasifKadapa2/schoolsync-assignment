"""Application factory: builds the FastAPI app and wires its parts together.

Run with `uvicorn app.main:create_app --factory`. A factory, rather than a module-level `app`,
means importing this module never reads settings, so tests can build an app with their own.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import __version__
from app.api import health
from app.api.deps import ApiKeys
from app.api.router import tenant_router
from app.config import Settings, get_settings
from app.db.pool import create_pool
from app.errors import install_error_handlers
from app.logging import configure_logging
from app.middleware import RequestContextMiddleware
from app.worker import BuildWorkers


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Fail fast at start-up if the database is unreachable, rather than on the first request.
        app.state.pool.open(wait=True, timeout=10)
        app.state.workers.start()
        try:
            yield
        finally:
            # Let running builds finish (or time out) without blocking the event loop.
            await asyncio.to_thread(app.state.workers.stop)
            app.state.pool.close()

    app = FastAPI(
        title="SchoolSync",
        version=__version__,
        summary="Checks AI-suggested table designs, versions them, and builds clean tables.",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.api_keys = ApiKeys.from_file(settings.tenants_file)
    app.state.pool = create_pool(settings, max_size=settings.db_pool_size)
    app.state.workers = BuildWorkers(settings)

    install_error_handlers(app)
    app.add_middleware(RequestContextMiddleware, max_body_bytes=settings.max_body_bytes)
    app.include_router(health.router)
    app.include_router(tenant_router)
    return app
