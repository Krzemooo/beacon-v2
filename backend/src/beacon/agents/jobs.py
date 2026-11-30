"""The machine agent's worker job."""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from beacon.agents.dispatch import expire_due
from beacon.clock import utcnow
from beacon.worker.registry import periodic


@periodic("agent_action_expiry", every=15, timeout=30)
async def agent_action_expiry(db: AsyncSession, payload: dict[str, Any]) -> None:
    """Actions nobody delivered in time become ``expired`` (audited) and are
    never sent. Runs whether or not agents are on now, so actions queued
    before the switch went off still end."""
    await expire_due(db, utcnow())
