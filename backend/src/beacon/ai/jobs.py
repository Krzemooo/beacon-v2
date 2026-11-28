"""The AI chat's worker jobs."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.ai import executor
from beacon.config import Settings
from beacon.domain.actions import ProposalStatus
from beacon.models import Proposal
from beacon.worker.registry import periodic


def ai_on(settings: Settings) -> bool:
    return settings.ai_enabled


@periodic("proposal_expiry", every=60, timeout=60)
async def proposal_expiry(db: AsyncSession, payload: dict[str, Any]) -> None:
    """Pending proposals past their time become ``expired`` (audited), so an
    old card cannot be approved after the world moved on. Runs whether or
    not AI is configured now: proposals made before it was switched off
    still expire."""
    rows = await db.scalars(
        select(Proposal)
        .where(
            Proposal.status == ProposalStatus.PENDING.value,
            Proposal.expires_at < datetime.now(UTC),
        )
        .with_for_update(skip_locked=True)
        .limit(500)
    )
    for row in rows.all():
        await executor.expire(db, row)
