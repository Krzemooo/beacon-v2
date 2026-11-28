"""``LISTEN beacon_agent_dispatch``: how any process reaches an agent socket.

The socket lives in the app process, but the code that queues an action or
revokes a machine may run elsewhere (the worker, a CLI in the container).
So they write their change and, in the same transaction, ``NOTIFY
beacon_agent_dispatch`` with a short text payload:

* ``action <action_id>``: an action was queued; send it if its machine's
  socket is here.
* ``close <machine_id> <code>``: close that machine's socket (revoked:
  4401, disabled: 4403).

A separate channel from ``beacon_events``: dispatch traffic is not for
panels, and must never be squeezed by the panel channel's size rule
(PLAN-004 §2.5, PLAN-009 contract change request 1).

Notifications are at-most-once. A missed ``action`` is picked up again by
the redelivery on every reconnect of this listener and of the agent; a
missed ``close`` by the gateway's check on every heartbeat.
"""

import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from beacon.agents.gateway import AgentGateway
from beacon.config import Settings
from beacon.hub import Hub
from beacon.realtime.bus import AGENT_DISPATCH_CHANNEL, Listener

log = logging.getLogger(__name__)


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


class DispatchListener(Listener):
    """The bus listener's reconnect loop, on the dispatch channel."""

    def __init__(
        self,
        database_url: str,
        gateway: AgentGateway,
        hub: Hub,
        sessions: async_sessionmaker[AsyncSession],
        settings: Settings,
    ) -> None:
        super().__init__(database_url, hub, sessions, settings, channel=AGENT_DISPATCH_CHANNEL)
        self.gateway = gateway

    def _on_notification(self, connection: object, pid: int, channel: str, payload: str) -> None:
        word, _, rest = payload.partition(" ")
        if word == "action":
            self.gateway.spawn(self.gateway.deliver(rest.strip()))
        elif word == "close":
            parts = rest.split()
            if len(parts) == 2 and parts[1].isdigit():
                self.gateway.spawn(self.gateway.close_machine(parts[0], int(parts[1])))
        else:
            log.warning("ignoring an unknown dispatch notification %r", payload[:60])

    def on_reconnected(self) -> None:
        # Anything queued while we were away: send it now.
        self.gateway.spawn(self.gateway.deliver_pending())
