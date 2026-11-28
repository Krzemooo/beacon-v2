"""Beacon's MCP server: the tool registry and the one place that uses the SDK.

Packages add tools with a decorator, at import time (see ``beacon/plugins.py``):

    @tool("ledger_digest", requires="session")
    async def ledger_digest(call: ToolCall, limit: int = 20) -> Digest:
        '''What the agents on this project noted recently.'''
        ...

A tool's first parameter is always a ``ToolCall`` (who is calling and a
database session); the rest are the tool's own arguments, which the SDK turns
into the JSON schema clients see. Every tool also gets an optional
``session_id`` argument, so a client that cannot send the
``X-Beacon-Session`` header can still act as its session.

The wrapper around each tool:

* resolves the caller to a session principal when a session id is given,
  refusing a session that another machine reported;
* enforces ``requires="session"``;
* writes one audit row per call, action ``mcp.<tool>``, and commits it
  together with the tool's own writes.

The SDK (``mcp``, pinned exactly in pyproject.toml) changes quickly in 2.x,
so only ``MCPServer``, ``tool()``, ``streamable_http_app()`` and
``session_manager`` are used, and only in this file. This package is
``beacon.mcp``; ``from mcp... import`` below still means the SDK, because
Python 3 imports are absolute.
"""

import inspect
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import ASGIApp

from beacon import audit
from beacon.auth.principals import Principal, SessionNotOnMachine, session_principal
from beacon.config import Settings
from beacon.mcp.auth import Caller, current_caller

Requires = Literal["machine", "session"]

# The extra argument every tool accepts. Annotated attaches the description
# to the type, and the SDK copies it into the tool's JSON schema.
SessionIdArg = Annotated[
    str | None,
    Field(
        description=(
            "Your Beacon session id, if you know it (Beacon may tell a session its id when "
            "it starts). Omit it to call as the machine."
        )
    ),
]


@dataclass(frozen=True)
class ToolCall:
    """What a tool receives besides its own arguments."""

    principal: Principal
    # The tool's writes go here; the wrapper commits them with the audit row.
    # A tool must not commit itself.
    db: AsyncSession
    settings: Settings


class ToolRefused(Exception):
    """Raise from a tool to refuse the call. The client gets the message as a
    tool error and the audit row says ``denied``."""


ToolFn = Callable[..., Awaitable[Any]]
# Decides from the settings whether a tool is offered at all.
ToolEnabled = Callable[[Settings], bool]


def _always(settings: Settings) -> bool:
    return True


@dataclass(frozen=True)
class ToolSpec:
    name: str
    fn: ToolFn
    requires: Requires
    description: str
    # A tool whose feature is not configured is not listed at all, so an
    # agent never sees a tool that could only fail.
    enabled: ToolEnabled = _always


# Filled by @tool at import time; read when an app builds its server.
tools: dict[str, ToolSpec] = {}


def tool(
    name: str,
    *,
    requires: Requires = "machine",
    description: str | None = None,
    enabled: ToolEnabled = _always,
) -> Callable[[ToolFn], ToolFn]:
    """Register an MCP tool. ``description`` defaults to the docstring;
    ``enabled(settings)`` false leaves the tool out of that app's server."""

    def decorator(fn: ToolFn) -> ToolFn:
        if name in tools:
            raise ValueError(f"MCP tool {name!r} registered twice")
        params = list(inspect.signature(fn).parameters)
        if not params or params[0] != "call":
            raise TypeError(f"MCP tool {name!r}: the first parameter must be `call: ToolCall`")
        if "session_id" in params:
            raise TypeError(f"MCP tool {name!r}: `session_id` is added by the registry")
        tools[name] = ToolSpec(
            name=name,
            fn=fn,
            requires=requires,
            description=description or inspect.getdoc(fn) or "",
            enabled=enabled,
        )
        return fn

    return decorator


class McpFacade:
    """The SDK server for one app: an ASGI endpoint and its lifespan."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._server: MCPServer[Any] = MCPServer(name="beacon")
        for spec in tools.values():
            if settings is not None and not spec.enabled(settings):
                continue
            self._server.tool(name=spec.name, description=spec.description)(_bind(spec))
        # Called exactly once: it also creates the session manager.
        self._server.streamable_http_app(
            # Stateless with plain JSON answers: every POST stands alone, so
            # there is no session state to lose on a restart, and a reverse
            # proxy sees ordinary request/response traffic.
            stateless_http=True,
            json_response=True,
            # Explicit on purpose. Without it the SDK allows only localhost
            # Host headers and would refuse every call through a reverse
            # proxy. Host is not checked; the DNS-rebinding defence is the
            # Origin check in auth.py, which refuses every browser request.
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )

    @property
    def endpoint(self) -> ASGIApp:
        """The ASGI app that answers ``/mcp`` (wrap it with ``McpAuth``)."""
        return self._server.session_manager.handle_request

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        """Run in the app's lifespan; ``endpoint`` works only inside it."""
        async with self._server.session_manager.run():
            yield


def _bind(spec: ToolSpec) -> ToolFn:
    """The function the SDK registers for ``spec``.

    Its signature, which the SDK reads to build the JSON schema, is the
    tool's own minus ``call``, plus ``session_id``.
    """

    async def call_tool(**arguments: Any) -> Any:
        session_id = arguments.pop("session_id", None)
        return await _run(spec, session_id, arguments)

    signature = inspect.signature(spec.fn, eval_str=True)
    params = list(signature.parameters.values())[1:]
    params.append(
        inspect.Parameter(
            "session_id", inspect.Parameter.KEYWORD_ONLY, default=None, annotation=SessionIdArg
        )
    )
    # inspect.signature() returns __signature__ when a function has one, so
    # the SDK sees the tool's arguments instead of **arguments. The SDK also
    # reads type hints from __annotations__, so that is kept in step.
    call_tool.__signature__ = signature.replace(parameters=params)  # type: ignore[attr-defined]
    call_tool.__annotations__ = {p.name: p.annotation for p in params} | {
        "return": signature.return_annotation
    }
    call_tool.__name__ = spec.name
    return call_tool


async def _run(spec: ToolSpec, session_id: str | None, arguments: dict[str, Any]) -> Any:
    caller = current_caller()
    if caller is None:
        # Only reachable if the endpoint is mounted without McpAuth.
        raise ToolError("not authenticated")

    action = f"mcp.{spec.name}"
    payload = {"arguments": arguments, "session_id": session_id}
    async with caller.session_factory() as db:
        principal = caller.machine
        try:
            principal = await _principal(db, caller, session_id)
            if spec.requires == "session" and principal.kind != "session":
                raise ToolRefused(
                    f"{spec.name} needs a session: pass `session_id` or the X-Beacon-Session header"
                )
            result = await spec.fn(
                ToolCall(principal=principal, db=db, settings=caller.settings), **arguments
            )
        except (ToolRefused, SessionNotOnMachine) as exc:
            await _audit_failure(db, principal, action, payload, "denied")
            # ToolError is the SDK's "expected" failure: the client gets the
            # message as a tool error, without a traceback in the server log.
            raise ToolError(str(exc)) from None
        except Exception:
            await _audit_failure(db, principal, action, payload, "error")
            raise
        audit.record(db, principal, action, target=principal.session_id, payload=payload)
        await db.commit()
        return result


async def _principal(db: AsyncSession, caller: Caller, session_id: str | None) -> Principal:
    """The machine, or one of its sessions when a session id was given."""
    header = caller.session_header
    if session_id is not None and header is not None and session_id != header:
        raise ToolRefused("the session_id argument and the X-Beacon-Session header differ")
    wanted = session_id or header
    if wanted is None:
        return caller.machine
    return await session_principal(db, caller.machine, wanted)


async def _audit_failure(
    db: AsyncSession,
    principal: Principal,
    action: str,
    payload: dict[str, Any],
    outcome: audit.Outcome,
) -> None:
    # Drop whatever the tool wrote before failing; keep only the audit row.
    await db.rollback()
    audit.record(
        db, principal, action, target=principal.session_id, payload=payload, outcome=outcome
    )
    await db.commit()
