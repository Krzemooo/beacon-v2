"""Who is calling ``/mcp``: the ASGI wrapper in front of the MCP SDK.

The SDK's endpoint is a plain ASGI application, not a FastAPI route, so
FastAPI dependencies (``Depends(...)``) do not run for it. This wrapper does
their job by hand, before the SDK sees the request:

* any ``Origin`` header gets 403. Browsers send one on every cross-origin
  request (and on every POST), command-line MCP clients send none, so this
  shuts out a web page trying to reach Beacon through the user's browser
  (DNS rebinding) without affecting real clients;
* a ``Bearer bm_…`` token of a live enrolled machine is required, otherwise
  401. v1 HMAC tokens are ingest-only and are refused here;
* the caller is put into a ``ContextVar``, where the tool wrapper in
  ``server.py`` picks it up.

An ASGI application is any ``async`` callable taking ``(scope, receive,
send)``: ``scope`` is a dict describing the request (method, path, headers
as raw byte pairs), ``receive`` returns the next chunk of the request body
and ``send`` emits the response. Wrapping one is just calling it, with
whatever checks you like before.
"""

from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from beacon.auth.principals import Principal, authenticate_machine, bearer_token
from beacon.config import Settings

# The header a client uses to act as one of its machine's sessions.
SESSION_HEADER = "x-beacon-session"


@dataclass(frozen=True)
class Caller:
    """Everything a tool call needs to know about the HTTP request behind it."""

    # Always a machine principal here; the tool wrapper narrows it to a session.
    machine: Principal
    # The X-Beacon-Session header, if the client sent one.
    session_header: str | None
    # Opens a database session for the tool call.
    session_factory: Callable[[], AsyncSession]
    # The app's settings (the ones create_app was given).
    settings: Settings


# A ContextVar is a variable whose value belongs to the current task (and the
# tasks it starts), not to the whole process. Two requests handled at the
# same time each see their own Caller, which a module-level global could not
# guarantee. The SDK runs the tool in a task started from inside this
# request, and a new asyncio task starts with a copy of its parent's
# context, so the value set below is visible there.
_caller: ContextVar[Caller | None] = ContextVar("beacon_mcp_caller", default=None)


def current_caller() -> Caller | None:
    """The caller of the MCP request being handled, if any."""
    return _caller.get()


class McpAuth:
    """ASGI middleware: authenticate, remember the caller, then call ``app``."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Headers(scope=...) gives case-insensitive access to the raw header
        # pairs in the scope.
        headers = Headers(scope=scope)
        if "origin" in headers:
            response = JSONResponse(
                {"detail": "browser requests are not accepted on /mcp"}, status_code=403
            )
            await response(scope, receive, send)
            return

        # scope["app"] is the application that received the request (Beacon's
        # FastAPI app); its state holds the database session factory created
        # in the lifespan.
        session_factory = scope["app"].state.session_factory
        principal = None
        token = bearer_token(headers.get("authorization"))
        if token is not None:
            async with session_factory() as db:
                principal = await authenticate_machine(db, token)
        if principal is None:
            response = JSONResponse(
                {"detail": "expected a Bearer token of an enrolled machine"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return

        caller = Caller(
            machine=principal,
            session_header=headers.get(SESSION_HEADER) or None,
            session_factory=session_factory,
            settings=scope["app"].state.settings,
        )
        # set() returns a token that reset() uses to restore the previous
        # value, so nothing leaks past this request even if the task is reused.
        reset_token = _caller.set(caller)
        try:
            await self.app(scope, receive, send)
        finally:
            _caller.reset(reset_token)
