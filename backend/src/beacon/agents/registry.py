"""The open agent sockets of this app process, one per machine.

In memory only: a socket is a live object in one process. Everything other
processes need to know (presence, actions) is in the database; they reach
a socket through ``NOTIFY beacon_agent_dispatch`` and the listener of the
process that holds it (``beacon/agents/dispatch.py``).
"""

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field
from typing import Any

from starlette.websockets import WebSocket, WebSocketState

log = logging.getLogger(__name__)


@dataclass(eq=False)
class Connection:
    """One agent's socket. ``eq=False``: two connections are the same only
    if they are the same object, never because their fields match."""

    machine_id: str
    machine_name: str
    conn_id: str
    websocket: WebSocket
    platform: str
    capabilities: dict[str, Any]
    # Set once Beacon decided to close it, with the code it used.
    close_code: int | None = None
    # One writer at a time: two tasks writing frames concurrently could
    # interleave them on the wire.
    _send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def send(self, text: str) -> None:
        async with self._send_lock:
            await self.websocket.send_text(text)

    async def close(self, code: int, reason: str = "") -> None:
        if self.close_code is None:
            self.close_code = code
        # Closing an already closed socket raises; whichever side closed
        # first, the end result is the same.
        with contextlib.suppress(Exception):
            if self.websocket.application_state != WebSocketState.DISCONNECTED:
                await self.websocket.close(code=code, reason=reason)


class Registry:
    def __init__(self) -> None:
        self._by_machine: dict[str, Connection] = {}

    def __len__(self) -> int:
        return len(self._by_machine)

    def get(self, machine_id: str) -> Connection | None:
        return self._by_machine.get(machine_id)

    def machine_ids(self) -> list[str]:
        return list(self._by_machine)

    def add(self, conn: Connection) -> Connection | None:
        """Register ``conn``; returns the connection it replaces, if any.
        The caller closes that one with 4409 (one socket per machine)."""
        old = self._by_machine.get(conn.machine_id)
        self._by_machine[conn.machine_id] = conn
        return old

    def remove(self, conn: Connection) -> bool:
        """Forget ``conn`` if it is still the machine's current connection.
        False when a newer connection has already replaced it."""
        if self._by_machine.get(conn.machine_id) is conn:
            del self._by_machine[conn.machine_id]
            return True
        return False

    async def close(self, machine_id: str, code: int, reason: str = "") -> bool:
        conn = self._by_machine.get(machine_id)
        if conn is None:
            return False
        log.info("closing the agent socket of %s with %d", conn.machine_name, code)
        await conn.close(code, reason)
        return True

    async def close_all(self, code: int = 1001) -> None:
        for conn in list(self._by_machine.values()):
            await conn.close(code, "Beacon is shutting down")
