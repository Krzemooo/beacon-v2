"""The FastAPI application.

Run it with ``uvicorn --factory beacon.main:create_app``. A factory, not a
module-level ``app``, so tests can build an app with their own settings.
"""

import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from beacon import plugins
from beacon.api import audit, auth, events, health, install, machines, projects, sessions, stream
from beacon.auth.throttle import LoginThrottle
from beacon.config import Settings, get_settings
from beacon.db import create_engine, create_session_factory
from beacon.errors import DomainError
from beacon.hub import Hub
from beacon.limits import BodyLimitMiddleware
from beacon.realtime.bus import Listener
from beacon.spa import SpaStaticFiles


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    logging.basicConfig(level=settings.log_level)
    # Import every module that registers a hook contributor (and, later,
    # jobs and MCP tools) before the first request.
    plugins.load()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        # Runs once at startup (before the yield) and once at shutdown (after).
        # Resources created here live on app.state for the whole process.
        app.state.settings = settings
        app.state.engine = create_engine(settings.database_url)
        app.state.session_factory = create_session_factory(app.state.engine)
        app.state.hub = Hub()
        app.state.login_throttle = LoginThrottle()
        # Receives every NOTIFY on beacon_events (from this process or the
        # worker) and hands it to the hub, which feeds the SSE connections.
        app.state.listener = Listener(
            settings.database_url, app.state.hub, app.state.session_factory, settings
        )
        listening = asyncio.create_task(app.state.listener.run())
        try:
            yield
        finally:
            listening.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await listening
            await app.state.engine.dispose()

    app = FastAPI(title="Beacon", lifespan=lifespan)
    app.add_middleware(BodyLimitMiddleware, max_body_bytes=settings.max_body_bytes)

    @app.exception_handler(DomainError)
    async def domain_error(request: Request, exc: DomainError) -> JSONResponse:
        # Services raise NotFound/Conflict/...; this is the one place that
        # turns them into HTTP, in the same {"detail": ...} shape FastAPI
        # uses for its own errors.
        return JSONResponse({"detail": exc.message}, status_code=exc.status_code)

    for router in (
        health.router,
        auth.router,
        sessions.router,
        stream.router,
        machines.panel,
        machines.public,
        events.router,
        audit.router,
        projects.router,
    ):
        app.include_router(router, prefix="/api")
    # Beacon v1 reporters post to /events and /enroll at the root. Same
    # routes, hidden from the API docs so they are not listed twice.
    app.include_router(events.router, include_in_schema=False)
    app.include_router(machines.public, include_in_schema=False)
    # The install script and reporter files, at the root so the install
    # command stays short.
    app.include_router(install.router)

    # Mounted last: routes registered above win, everything else is the panel.
    if settings.static_dir is not None and settings.static_dir.is_dir():
        app.mount("/", SpaStaticFiles(settings.static_dir), name="panel")

    return app
