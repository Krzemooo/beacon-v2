"""The board: list sessions, look at one, acknowledge its alert."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import AwareDatetime, BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import projects
from beacon.agents.linking import started_by_beacon
from beacon.api.deps import CurrentUser, Db, SettingsDep
from beacon.api.schemas import EventSummary, SessionDetail, SessionSummary
from beacon.clock import utcnow
from beacon.config import Settings
from beacon.domain.sessions import acknowledge_session
from beacon.hub import Message
from beacon.models import AgentSession, Event
from beacon.realtime.bus import rehydrator

# Every route in this router needs a logged-in user.
router = APIRouter(prefix="/sessions", tags=["sessions"], dependencies=[CurrentUser])

RECENT_EVENTS = 50


@rehydrator("session")
async def _session_message(db: AsyncSession, session_id: str, settings: Settings) -> Message | None:
    """Rebuild a session message too big for a notification."""
    row = await db.get(AgentSession, session_id)
    if row is None:
        return None
    summary = await _summary(db, row, settings)
    return {"type": "session", "session": summary.model_dump(mode="json")}


async def _summary(
    db: AsyncSession, row: AgentSession, settings: Settings, *, full_message: bool = False
) -> SessionSummary:
    linked = await started_by_beacon(db, [row.session_id])
    stale_after = await projects.stale_after_for(db, row.project_id, settings.stale_after)
    return SessionSummary.build(
        row,
        utcnow(),
        stale_after,
        started_by_beacon=bool(linked),
        full_message=full_message,
    )


LIST_LIMIT = 500


@router.get("", response_model=list[SessionSummary])
async def list_sessions(
    db: Db,
    settings: SettingsDep,
    project: Annotated[str | None, Query()] = None,
    include_unlinked: Annotated[bool, Query()] = False,
) -> list[SessionSummary]:
    """Newest activity first; ``?project=<slug>`` keeps one project's sessions.

    Only sessions that belong to a project are listed, unless
    ``?include_unlinked=true`` (a repo removed from its project leaves
    sessions behind with no project)."""
    query = select(AgentSession).order_by(AgentSession.last_event_received_at.desc())
    if not include_unlinked:
        # Filter before LIST_LIMIT so unlinked rows never crowd out linked ones.
        query = query.where(AgentSession.project_id.is_not(None))
    if project is not None:
        # Raises NotFound (a 404) for an unknown slug, so a typo is not
        # mistaken for "a project with no sessions".
        found = await projects.get_by_slug(db, project)
        query = query.where(AgentSession.project_id == found.project_id)
    rows = list(await db.scalars(query.limit(LIST_LIMIT)))
    linked = await started_by_beacon(db, [row.session_id for row in rows])
    # Each session is judged by its own project's threshold, all loaded in
    # one query (never one per row).
    thresholds = await projects.stale_thresholds(
        db, [row.project_id for row in rows], settings.stale_after
    )
    now = utcnow()
    return [
        SessionSummary.build(
            row,
            now,
            thresholds.for_project(row.project_id),
            started_by_beacon=row.session_id in linked,
        )
        for row in rows
    ]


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
    summary = await _summary(db, row, settings, full_message=True)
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
    row = await acknowledge_session(db, session_id, body.seen_event_received_at, settings)
    await db.commit()
    return await _summary(db, row, settings)
