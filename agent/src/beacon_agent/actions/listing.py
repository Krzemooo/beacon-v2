"""``list_sessions``: the sessions this agent started, newest first."""

from __future__ import annotations

from typing import Any

from beacon_agent.actions.base import Handler
from beacon_agent.protocol import Action
from beacon_agent.registry import Registry


def list_sessions_handler(registry: Registry) -> Handler:
    # A closure: the inner function keeps a reference to `registry`, so the
    # executor's table can hold a plain `handler(action)` callable.
    async def list_sessions(action: Action) -> dict[str, Any]:
        return {"sessions": registry.listing()}

    return list_sessions
