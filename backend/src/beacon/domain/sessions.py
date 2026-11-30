"""Session writes shared by the panel route and the chat's ``ack_session``
action, so both acknowledge an alert by exactly the same rule."""

from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from beacon import projects
from beacon.agents.linking import started_by_beacon
from beacon.api.schemas import SessionSummary
from beacon.config import Settings
from beacon.errors import NotFound
from beacon.models import AgentSession
from beacon.realtime.bus import notify


async def announce(db: AsyncSession, row: AgentSession, settings: Settings) -> None:
    """Tell open panels about this session once the transaction commits."""
    linked = await started_by_beacon(db, [row.session_id])
    stale_after = await projects.stale_after_for(db, row.project_id, settings.stale_after)
    summary = SessionSummary.build(
        row, datetime.now(UTC), stale_after, started_by_beacon=bool(linked)
    )
    await notify(db, "session", {"session": summary.model_dump(mode="json")}, ref=row.session_id)


async def acknowledge_session(
    db: AsyncSession, session_id: str, seen_event_received_at: datetime, settings: Settings
) -> AgentSession:
    """Silence this session's alert until an event newer than
    ``seen_event_received_at`` (the one the human saw). Idempotent; the
    caller commits."""
    row = await db.get(AgentSession, session_id)
    if row is None:
        raise NotFound("unknown session")
    now = datetime.now(UTC)
    # Never in the future (that would silence events not yet received), and
    # never moving an earlier acknowledgement backwards.
    acked_at = min(seen_event_received_at, now)
    if row.acked_at is None or row.acked_at < acked_at:
        row.acked_at = acked_at
    await db.flush()
    await announce(db, row, settings)
    return row
