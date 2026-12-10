"""The FastAPI application.

Run it with ``uvicorn --factory beacon.main:create_app``. A factory, not a
module-level ``app``, so tests can build an app with their own settings.
"""

import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.routing import Route

from beacon import logs, plugins
from beacon.agents import gateway as agent_gateway
from beacon.agents.gateway import AgentGateway
from beacon.agents.listener import DispatchListener
from beacon.ai.client import AiClient
from beacon.ai.runner import ChatRunner
from beacon.api import (
    action_policies,
    agents,
    ai_status,
    audit,
    auth,
    chat,
    events,
    health,
    install,
    kb,
    knowledge,
    knowledge_panel,
    ledger,
    llm,
    machines,
    projects,
    proposals,
    reviews,
    session_messages,
    sessions,
    stream,
    tasks,
    waiting_replies,
)
from beacon.auth.throttle import LoginThrottle
from beacon.config import Settings, get_settings
from beacon.db import create_engine, create_session_factory
from beacon.errors import DomainError
from beacon.github.client import GitHubClient
from beacon.hub import Hub
from beacon.kb import build_kb
from beacon.ledger import partitions as ledger_partitions
from beacon.limits import BodyLimitMiddleware
from beacon.llm.phoenix import PhoenixClient
from beacon.mcp.auth import McpAuth
from beacon.mcp.server import McpFacade
from beacon.realtime.bus import Listener
from beacon.security import OriginCheckMiddleware, SecurityHeadersMiddleware
from beacon.spa import SpaStaticFiles

log = logging.getLogger(__name__)


async def _reconcile_ledger(app: FastAPI) -> None:
    """Ledger partitions for projects that predate the ledger, and the next
    days' ephemeral partitions. Best effort: the worker's daily job does the
    same, so a failure here is logged, not fatal."""
    try:
        async with app.state.session_factory() as db:
            await ledger_partitions.reconcile(db, datetime.now(UTC).date())
            await db.commit()
    except Exception:
        log.exception("ledger partition reconcile failed at startup")


async def _reset_agent_presence(app: FastAPI) -> None:
    """No agent socket survives a restart: close the rows that say otherwise."""
    try:
        async with app.state.session_factory() as db:
            await agent_gateway.mark_all_disconnected(db)
            await db.commit()
    except Exception:
        log.exception("cannot reset agent presence at startup")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    logs.configure(settings)
    # Import every module that registers a hook contributor, job or MCP tool
    # before the first request.
    plugins.load()
    # One MCP server per app: its session manager can run only once.
    mcp = McpFacade(settings) if settings.mcp_enabled else None

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        # Runs once at startup (before the yield) and once at shutdown (after).
        # Resources created here live on app.state for the whole process.
        app.state.settings = settings
        app.state.engine = create_engine(settings.database_url)
        app.state.session_factory = create_session_factory(app.state.engine)
        app.state.hub = Hub()
        app.state.login_throttle = LoginThrottle()
        # The model endpoint's client; builds nothing until the first call,
        # so with AI off it is inert.
        app.state.ai = AiClient(settings)
        # The GitHub App's client; reads no key and sends nothing until the
        # first call, and every call refuses while GitHub is off.
        app.state.github = GitHubClient(settings)
        # Runs chat turns in background tasks (see ai/runner.py).
        app.state.chat = ChatRunner(
            app.state.engine, app.state.session_factory, app.state.ai, settings
        )
        await _reconcile_ledger(app)
        # Machine agents' sockets (PLAN-009); the dispatch listener wakes this
        # process when an action is queued anywhere.
        app.state.agents = AgentGateway(app.state.session_factory, settings)
        await _reset_agent_presence(app)
        app.state.dispatch_listener = DispatchListener(
            settings.database_url,
            app.state.agents,
            app.state.hub,
            app.state.session_factory,
            settings,
        )
        dispatching = asyncio.create_task(app.state.dispatch_listener.run())
        # Receives every NOTIFY on beacon_events (from this process or the
        # worker) and hands it to the hub, which feeds the SSE connections.
        app.state.listener = Listener(
            settings.database_url, app.state.hub, app.state.session_factory, settings
        )
        listening = asyncio.create_task(app.state.listener.run())
        # The MCP SDK needs its own task group running for as long as the
        # app serves requests. nullcontext() is an "async with" that does
        # nothing, for when MCP is off.
        mcp_running = mcp.running() if mcp is not None else contextlib.nullcontext()
        try:
            async with mcp_running:
                yield
        finally:
            # The listeners first, so nothing new is handed to the agent
            # gateway while it closes its sockets and cancels its tasks.
            for task in (listening, dispatching):
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await app.state.agents.shutdown()
            await app.state.chat.shutdown()
            await app.state.ai.close()
            await app.state.github.close()
            await app.state.engine.dispose()

    # No /docs, /redoc or /openapi.json: they would describe every route to
    # anyone, unauthenticated, and Swagger UI loads scripts from a CDN. The
    # panel's schema is generated offline (beacon.openapi).
    app = FastAPI(
        title="Beacon", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    # The knowledge-base adapter, or None when the KB link is off. Building
    # it opens no connection (each call uses a short-lived client).
    app.state.kb = build_kb(settings)
    # The tracing server's client (LLM calls view); inert with Phoenix off.
    app.state.phoenix = PhoenixClient(settings)
    # add_middleware wraps: the last one added runs first. Headers outermost,
    # so even a refused request (403, 413) carries them.
    app.add_middleware(BodyLimitMiddleware, max_body_bytes=settings.max_body_bytes)
    app.add_middleware(OriginCheckMiddleware, public_url=settings.public_url)
    app.add_middleware(SecurityHeadersMiddleware)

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
        session_messages.router,
        waiting_replies.router,
        stream.router,
        machines.panel,
        machines.public,
        agents.router,
        agent_gateway.router,
        events.router,
        audit.router,
        projects.router,
        tasks.router,
        reviews.router,
        ledger.router,
        kb.router,
        knowledge.router,
        knowledge_panel.router,
        llm.router,
        ai_status.router,
        chat.router,
        proposals.router,
        action_policies.router,
    ):
        app.include_router(router, prefix="/api")
    # Beacon v1 reporters post to /events and /enroll at the root. Same
    # routes, hidden from the API docs so they are not listed twice.
    app.include_router(events.router, include_in_schema=False)
    app.include_router(machines.public, include_in_schema=False)
    # The install script and reporter files, at the root so the install
    # command stays short.
    app.include_router(install.router)
    if mcp is not None:
        # An exact Route, not a Mount: a Mount at /mcp would answer the bare
        # path with a redirect to /mcp/, which MCP clients do not follow.
        # A Route given an ASGI app (not a function) passes every method
        # through to it unchanged.
        app.router.routes.append(Route("/mcp", McpAuth(mcp.endpoint), include_in_schema=False))

    # Mounted last: routes registered above win, everything else is the panel.
    if settings.static_dir is not None and settings.static_dir.is_dir():
        app.mount("/", SpaStaticFiles(settings.static_dir), name="panel")

    return app
