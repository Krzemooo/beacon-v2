"""The board: list sessions, look at one, acknowledge its alert."""

from fastapi import APIRouter, HTTPException, status
from pydantic import AwareDatetime, BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.api.deps import CurrentUser, Db, SettingsDep, utcnow
from beacon.api.schemas import EventSummary, SessionDetail, SessionSummary
from beacon.config import Settings
from beacon.hub import Message
from beacon.models import AgentSession, Event
from beacon.realtime.bus import notify, rehydrator

# Every route in this router needs a logged-in user.
router = APIRouter(prefix="/sessions", tags=["sessions"], dependencies=[CurrentUser])

RECENT_EVENTS = 50


async def announce(db: AsyncSession, row: AgentSession, settings: Settings) -> None:
    """Tell open panels about this session once the transaction commits."""
    summary = SessionSummary.build(row, utcnow(), settings.stale_after)
    await notify(db, "session", {"session": summary.model_dump(mode="json")}, ref=row.session_id)


@rehydrator("session")
async def _session_message(db: AsyncSession, session_id: str, settings: Settings) -> Message | None:
    """Rebuild a session message too big for a notification."""
    row = await db.get(AgentSession, session_id)
    if row is None:
        return None
    summary = SessionSummary.build(row, utcnow(), settings.stale_after)
    return {"type": "session", "session": summary.model_dump(mode="json")}


LIST_LIMIT = 500


@router.get("", response_model=list[SessionSummary])
async def list_sessions(db: Db, settings: SettingsDep) -> list[SessionSummary]:
    """Newest activity first."""
    rows = await db.scalars(
        select(AgentSession).order_by(AgentSession.last_event_received_at.desc()).limit(LIST_LIMIT)
    )
    now = utcnow()
    return [SessionSummary.build(row, now, settings.stale_after) for row in rows]


@router.get("/{session_id}", response_model=SessionDetail)
async def get_session(session_id: str, db: Db, settings: SettingsDep) -> SessionDetail:
    row = await db.get(AgentSession, session_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown session")
    events = await db.scalars(
        select(Event)
        .where(Event.session_id == session_id)
        .order_by(Event.received_at.desc())
        .limit(RECENT_EVENTS)
    )
    summary = SessionSummary.build(row, utcnow(), settings.stale_after)
    # `**summary.model_dump()` unpacks the summary's fields as keyword
    # arguments, so the detail is "the summary plus recent_events".
    return SessionDetail(
        **summary.model_dump(), recent_events=[EventSummary.build(e) for e in events]
    )


class AckRequest(BaseModel):
    # The `last_event_received_at` the panel was showing when the user
    # clicked. Acknowledging "now" instead could also silence an event that
    # arrived after the panel drew the row.
    seen_event_received_at: AwareDatetime


@router.post("/{session_id}/ack", response_model=SessionSummary)
async def acknowledge(
    session_id: str, body: AckRequest, db: Db, settings: SettingsDep
) -> SessionSummary:
    """Silence this session's alert until an event newer than the one the
    user saw. Idempotent."""
    row = await db.get(AgentSession, session_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown session")
    now = utcnow()
    # Never in the future (that would silence events not yet received), and
    # never moving an earlier acknowledgement backwards.
    acked_at = min(body.seen_event_received_at, now)
    if row.acked_at is None or row.acked_at < acked_at:
        row.acked_at = acked_at
    await db.flush()
    await announce(db, row, settings)
    await db.commit()
    return SessionSummary.build(row, now, settings.stale_after)
