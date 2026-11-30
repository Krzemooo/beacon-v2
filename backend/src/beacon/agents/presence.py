"""Is a machine's agent connected, and what does the panel say about it.

Presence is read from ``agent_connections``, never from the in-memory
registry, so the worker and the panel agree with the gateway: a connection
counts while it is open (``disconnected_at IS NULL``) and its last
heartbeat is recent. The heartbeat check catches an app process that died
without closing its rows.
"""

from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.models import AgentConnection, Machine

# Two missed 30 s heartbeats, plus slack.
PRESENCE_WINDOW = timedelta(seconds=75)
# last_heartbeat_at is written at most this often (like machines.touch).
HEARTBEAT_RESOLUTION = timedelta(seconds=30)

AgentState = Literal["not_installed", "connected", "offline"]


def is_online(conn: AgentConnection | None, now: datetime) -> bool:
    return (
        conn is not None
        and conn.disconnected_at is None
        and conn.last_heartbeat_at > now - PRESENCE_WINDOW
    )


class AgentStatus(BaseModel):
    """The Machines page's Agent column for one machine."""

    # The per-machine opt-in (a human's toggle).
    enabled: bool
    # Whether this Beacon accepts agents at all (BEACON_AGENT_ENABLED).
    available: bool
    state: AgentState
    agent_version: str | None = None
    platform: str | None = None
    capabilities: dict[str, Any] | None = None
    managed_sessions: int | None = None
    connected_at: datetime | None = None
    disconnected_at: datetime | None = None
    last_heartbeat_at: datetime | None = None
    close_code: int | None = None

    @classmethod
    def build(
        cls, machine: Machine, conn: AgentConnection | None, now: datetime, available: bool
    ) -> "AgentStatus":
        if conn is None:
            return cls(enabled=machine.agent_enabled, available=available, state="not_installed")
        online = is_online(conn, now)
        return cls(
            enabled=machine.agent_enabled,
            available=available,
            state="connected" if online else "offline",
            agent_version=conn.agent_version,
            platform=conn.platform,
            capabilities=conn.capabilities,
            managed_sessions=conn.managed_sessions,
            connected_at=conn.connected_at,
            # A connection that went quiet without closing is offline since
            # its last heartbeat.
            disconnected_at=conn.disconnected_at or (None if online else conn.last_heartbeat_at),
            last_heartbeat_at=conn.last_heartbeat_at,
            close_code=conn.close_code,
        )


async def connections(db: AsyncSession, machine_ids: list[str]) -> dict[str, AgentConnection]:
    if not machine_ids:
        return {}
    rows = await db.scalars(
        select(AgentConnection).where(AgentConnection.machine_id.in_(machine_ids))
    )
    return {row.machine_id: row for row in rows}


async def online_connection(
    db: AsyncSession, machine_id: str, now: datetime
) -> AgentConnection | None:
    conn = await db.get(AgentConnection, machine_id, populate_existing=True)
    return conn if is_online(conn, now) else None
