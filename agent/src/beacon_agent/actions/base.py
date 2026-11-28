"""What runs an action once the connection has accepted it.

``Executor.run`` looks the action's kind up in a table of handlers. A kind
without a handler (or a handler this machine cannot offer, like
interactive sessions on Windows) is ``unsupported``. Handlers raise
``ActionFailed`` with one of the protocol's error codes; anything else
they raise becomes ``internal``, with the message kept short.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from beacon_agent import protocol
from beacon_agent.protocol import Action, ErrorCode

log = logging.getLogger(__name__)

Handler = Callable[[Action], Awaitable[dict[str, Any]]]
# How an executor tells the server about something that happened on its own
# (a session exited): a message type and its data.
Emit = Callable[[str, dict[str, Any]], Awaitable[None]]


class ActionFailed(Exception):
    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code: ErrorCode = code
        self.message = message


class Executor:
    def __init__(self) -> None:
        self.handlers: dict[str, Handler] = {}
        self.emit: Emit | None = None

    async def run(self, action: Action) -> dict[str, Any]:
        """The ``action_result`` data for ``action``. Never raises."""
        handler = self.handlers.get(action.kind)
        if handler is None:
            return protocol.result_error(
                action.action_id, "unsupported", f"{action.kind} is not supported here"
            )
        try:
            return protocol.result_ok(action.action_id, await handler(action))
        except ActionFailed as exc:
            return protocol.result_error(action.action_id, exc.code, exc.message)
        except Exception as exc:
            log.exception("action %s (%s) failed", action.action_id, action.kind)
            return protocol.result_error(
                action.action_id, "internal", f"{type(exc).__name__}: {exc}"[:500]
            )

    def capabilities(self) -> dict[str, Any]:
        return {"headless": False, "interactive": False, "resume": False}

    def managed(self) -> list[dict[str, Any]]:
        """Sessions this agent runs, for ``hello``."""
        return []

    def running(self) -> int:
        return 0

    def orphan_on_restart(self) -> bool:
        return False

    async def start(self) -> None:
        """Called once before the first connection (resume watching runs)."""

    async def close(self) -> None:
        """Called once at exit."""
