"""Waking the agent gateway: ``NOTIFY beacon_agent_dispatch``.

Delivered when the caller's transaction commits, never before; received
by ``beacon/agents/listener.py`` in the app process. Separate from the
listener so any module (the API, the dispatcher, the worker) can send one
without importing the gateway.
"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.realtime.bus import AGENT_DISPATCH_CHANNEL


async def _notify(db: AsyncSession, payload: str) -> None:
    await db.execute(
        text("SELECT pg_notify(:channel, :data)"),
        {"channel": AGENT_DISPATCH_CHANNEL, "data": payload},
    )


async def wake_for_action(db: AsyncSession, action_id: str) -> None:
    """Delivered when ``db``'s transaction commits, never before."""
    await _notify(db, f"action {action_id}")


async def request_close(db: AsyncSession, machine_id: str, code: int) -> None:
    await _notify(db, f"close {machine_id} {code}")
