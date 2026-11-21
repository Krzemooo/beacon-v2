"""POST /events: hook events from reporters on the machines.

The request body is Beacon v1's (ADR-008) unchanged, and the route is served
at both ``/events`` (where v1 reporters post) and ``/api/events``, so a
machine wired to v1 reports to v2 after changing nothing but ``BEACON_URL``.

Phase 1 always answers ``204 No Content``. v1 could answer ``200`` with a
directive (work handed back to the session); that returns in Phase 2.
"""

import logging
import time
from typing import Annotated, Any

from fastapi import APIRouter, Header, HTTPException, status
from pydantic import AfterValidator, AwareDatetime, BaseModel, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import machines
from beacon.api.deps import Db, HubDep, SettingsDep, utcnow
from beacon.api.schemas import SessionSummary
from beacon.domain.status import SessionStatus, status_for
from beacon.ingest import hmac_tokens
from beacon.models import AgentSession, Event

log = logging.getLogger(__name__)
router = APIRouter(tags=["ingest"])


def _truncate(limit: int) -> AfterValidator:
    # Truncate rather than reject: the reporter swallows every error so it
    # never breaks a hook, so a 422 would lose the event silently.
    return AfterValidator(lambda text: text[:limit] if text is not None else None)


Message = Annotated[str | None, _truncate(2000)]


class TmuxCapture(BaseModel):
    target: str = Field(max_length=200)
    capture: Annotated[str, _truncate(4000)]


class TranscriptTurn(BaseModel):
    role: str = Field(max_length=32)
    text: str = Field(max_length=4000)


class IngestEvent(BaseModel):
    """The ``POST /events`` body. Unknown fields are ignored (Pydantic's
    default), so a newer reporter sending extra fields still works."""

    event_id: str = Field(min_length=1, max_length=200)
    machine: str = Field(min_length=1, max_length=200)
    tool: str = Field(min_length=1, max_length=64)
    session_id: str = Field(min_length=1, max_length=200)
    project: str | None = Field(default=None, max_length=500)
    cwd: str | None = Field(default=None, max_length=4096)
    hook_event_name: str | None = Field(default=None, max_length=64)
    # Sent only with PermissionRequest; used in Phase 2 to match a tool grant.
    tool_name: str | None = None
    status: SessionStatus
    message: Message = None
    permission_mode: str | None = Field(default=None, max_length=64)
    # AwareDatetime: a timestamp without a timezone is rejected instead of
    # being silently read as local time.
    timestamp: AwareDatetime
    tmux: TmuxCapture | None = None
    transcript: list[TranscriptTurn] | None = Field(default=None, max_length=40)


async def _authorize(
    db: AsyncSession, authorization: str | None, event: IngestEvent, ingest_secret: str
) -> str | None:
    """Check the credential against this event. Two kinds are accepted:

    * a **session-bound HMAC token** (``v1.…``) minted from the shared ingest
      secret: valid only for exactly this machine and session;
    * a **machine token** (``bm_…``) from enrollment: valid only for events
      that carry the name the machine was enrolled under.

    Returns the enrolled machine's id for a machine token, else None.
    """
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "expected a Bearer token")

    if hmac_tokens.looks_like_ingest_token(token):
        try:
            claims = hmac_tokens.verify_token(token, ingest_secret, int(time.time()))
            hmac_tokens.check_binding(claims, machine=event.machine, session_id=event.session_id)
        except hmac_tokens.IngestTokenError as exc:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc
        return None

    machine = await machines.authenticate(db, token)
    if machine is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "unknown or revoked machine token")
    if machine.name != event.machine:
        # Said out loud because it is the classic silent failure: a machine
        # enrolled as "studio" whose hooks report as "studio.local".
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            f"this token belongs to machine {machine.name!r}, the event says {event.machine!r}",
        )
    return machine.machine_id


@router.post("/events", status_code=status.HTTP_204_NO_CONTENT)
async def ingest_event(
    event: IngestEvent,
    db: Db,
    hub: HubDep,
    settings: SettingsDep,
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    secret = settings.ingest_secret.get_secret_value() if settings.ingest_secret else ""
    machine_id = await _authorize(db, authorization, event, secret)

    # A session belongs to the machine that first reported it. Without this
    # check, any machine could overwrite another machine's session status.
    owner = await db.scalar(
        select(AgentSession.machine).where(AgentSession.session_id == event.session_id)
    )
    if owner is not None and owner != event.machine:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "session belongs to another machine")

    received_at = utcnow()
    new_status = status_for(event.hook_event_name, event.status)

    # 1. Create the session, or bring it up to date. The `where` makes an
    #    event that is *older* than what the session already shows (a late
    #    retry) leave the session alone; it is still stored below.
    session_values: dict[str, Any] = {
        "session_id": event.session_id,
        "machine": event.machine,
        "tool": event.tool,
        "project": event.project,
        "cwd": event.cwd,
        "status": new_status,
        "last_message": event.message,
        "first_seen_at": received_at,
        "last_event_at": event.timestamp,
        "last_event_received_at": received_at,
    }
    upsert = insert(AgentSession).values(session_values)
    updated = [
        "project",
        "cwd",
        "status",
        "last_message",
        "last_event_at",
        "last_event_received_at",
    ]
    await db.execute(
        upsert.on_conflict_do_update(
            index_elements=[AgentSession.session_id],
            # `excluded` is Postgres's name for the row we tried to insert.
            set_={column: upsert.excluded[column] for column in updated},
            where=AgentSession.last_event_at <= upsert.excluded.last_event_at,
        )
    )

    # 2. Store the event, unless this event_id was stored before (a retried
    #    POST). RETURNING gives back the id only if a row was really inserted.
    inserted = await db.scalar(
        insert(Event)
        .values(
            event_id=event.event_id,
            session_id=event.session_id,
            machine=event.machine,
            tool=event.tool,
            hook_event_name=event.hook_event_name,
            status=new_status,
            message=event.message,
            permission_mode=event.permission_mode,
            event_at=event.timestamp,
            received_at=received_at,
            tmux=event.tmux.model_dump() if event.tmux else None,
            transcript=[turn.model_dump() for turn in event.transcript]
            if event.transcript
            else None,
        )
        .on_conflict_do_nothing(index_elements=[Event.event_id])
        .returning(Event.event_id)
    )
    if inserted is None:
        # A duplicate. Roll back step 1 too, so a retry changes nothing.
        await db.rollback()
        return
    if machine_id is not None:
        await machines.touch(db, machine_id, received_at)
    await db.commit()

    # 3. Tell open panels. Only after the commit: never announce a state the
    #    database does not hold.
    row = await db.get_one(AgentSession, event.session_id)
    summary = SessionSummary.build(row, received_at, settings.stale_after)
    hub.publish({"type": "session", "session": summary.model_dump(mode="json")})
