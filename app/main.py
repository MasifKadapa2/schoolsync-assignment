"""Application factory: builds the FastAPI app and wires its parts together.

Run with `uvicorn app.main:create_app --factory`. A factory, rather than a module-level `app`,
means importing this module never reads settings, so tests can build an app with their own.
"""

from fastapi import FastAPI

from app import __version__
from app.api import health
from app.config import Settings, get_settings


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    app = FastAPI(
        title="SchoolSync",
        version=__version__,
        summary="Checks AI-suggested table designs, versions them, and builds clean tables.",
    )
    app.state.settings = settings
    app.include_router(health.router)
    return app
