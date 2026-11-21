"""The FastAPI application.

Run it with ``uvicorn --factory beacon.main:create_app``. A factory, not a
module-level ``app``, so tests can build an app with their own settings.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from beacon.api import health
from beacon.config import Settings, get_settings
from beacon.db import create_engine
from beacon.spa import SpaStaticFiles


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    logging.basicConfig(level=settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Runs once at startup (before the yield) and once at shutdown (after).
        # Resources created here live on app.state for the whole process.
        app.state.settings = settings
        app.state.engine = create_engine(settings.database_url)
        try:
            yield
        finally:
            await app.state.engine.dispose()

    app = FastAPI(title="Beacon", lifespan=lifespan)
    app.include_router(health.router, prefix="/api")

    # Mounted last: routes registered above win, everything else is the panel.
    if settings.static_dir is not None and settings.static_dir.is_dir():
        app.mount("/", SpaStaticFiles(settings.static_dir), name="panel")

    return app
