"""POST /events: hook events from reporters on the machines.

The request body is Beacon v1's (ADR-008) unchanged, and the route is served
at both ``/events`` (where v1 reporters post) and ``/api/events``, so a
machine wired to v1 reports to v2 after changing nothing but ``BEACON_URL``.

Phase 1 always answers ``204 No Content``. v1 could answer ``200`` with a
directive (work handed back to the session); that returns in Phase 2.
"""

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Header, HTTPException, status
from pydantic import AfterValidator, AwareDatetime, BaseModel, Field
from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert

from beacon import machines, projects
from beacon.api.deps import Db, HubDep, SettingsDep, utcnow
from beacon.api.schemas import SessionSummary
from beacon.auth.principals import authenticate_ingest
from beacon.domain.remotes import normalize_remote
from beacon.domain.status import SessionStatus, status_for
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
    # Git context (v2 reporters). The remote may carry credentials; only its
    # normalised form is ever stored.
    git_remote: str | None = Field(default=None, max_length=500)
    git_branch: str | None = Field(default=None, max_length=255)
    git_head: str | None = Field(default=None, max_length=40)
    # Claude Code's Stop input: true when this Stop follows a Stop hook that
    # already kept the session going. Hook-output contributors use it to
    # avoid loops.
    stop_hook_active: bool = False


@router.post("/events", status_code=status.HTTP_204_NO_CONTENT)
async def ingest_event(
    event: IngestEvent,
    db: Db,
    hub: HubDep,
    settings: SettingsDep,
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    secret = settings.ingest_secret.get_secret_value() if settings.ingest_secret else ""
    principal = await authenticate_ingest(
        db, authorization, machine=event.machine, session_id=event.session_id, ingest_secret=secret
    )

    # A session belongs to the machine that first reported it. Without this
    # check, any machine could overwrite another machine's session status.
    owner = await db.scalar(
        select(AgentSession.machine).where(AgentSession.session_id == event.session_id)
    )
    if owner is not None and owner != event.machine:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "session belongs to another machine")

    received_at = utcnow()
    new_status = status_for(event.hook_event_name, event.status)
    git_remote = normalize_remote(event.git_remote)
    project_id = await projects.project_for_remote(db, git_remote)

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
        "project_id": project_id,
        "git_remote": git_remote,
        "git_branch": event.git_branch,
        "git_head": event.git_head,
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
    # `excluded` is Postgres's name for the row we tried to insert.
    set_: dict[str, Any] = {column: upsert.excluded[column] for column in updated}
    # Git fields: an event without git info (an older reporter, a hook that
    # skipped the lookup) keeps what the session already has.
    for column in ("git_remote", "git_branch", "git_head"):
        set_[column] = func.coalesce(upsert.excluded[column], getattr(AgentSession, column))
    # The project follows the remote: re-resolved whenever a remote is sent.
    set_["project_id"] = case(
        (upsert.excluded.git_remote.is_(None), AgentSession.project_id),
        else_=upsert.excluded.project_id,
    )
    await db.execute(
        upsert.on_conflict_do_update(
            index_elements=[AgentSession.session_id],
            set_=set_,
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
    if principal.machine_id is not None:
        await machines.touch(db, principal.machine_id, received_at)
    await db.commit()

    # 3. Tell open panels. Only after the commit: never announce a state the
    #    database does not hold.
    row = await db.get_one(AgentSession, event.session_id)
    summary = SessionSummary.build(row, received_at, settings.stale_after)
    hub.publish({"type": "session", "session": summary.model_dump(mode="json")})
