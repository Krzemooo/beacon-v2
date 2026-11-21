"""The board: list sessions, look at one, acknowledge its alert."""

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select

from beacon.api.deps import CurrentUser, Db, HubDep, SettingsDep, utcnow
from beacon.api.schemas import EventSummary, SessionDetail, SessionSummary
from beacon.models import AgentSession, Event

# Every route in this router needs a logged-in user.
router = APIRouter(prefix="/sessions", tags=["sessions"], dependencies=[CurrentUser])

RECENT_EVENTS = 50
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


@router.post("/{session_id}/ack", response_model=SessionSummary)
async def acknowledge(
    session_id: str, db: Db, hub: HubDep, settings: SettingsDep
) -> SessionSummary:
    """Silence this session's alert until its next event. Idempotent."""
    row = await db.get(AgentSession, session_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown session")
    now = utcnow()
    row.acked_at = now
    await db.commit()
    summary = SessionSummary.build(row, now, settings.stale_after)
    hub.publish({"type": "session", "session": summary.model_dump(mode="json")})
    return summary
