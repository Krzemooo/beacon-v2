"""POST /events: hook events from reporters on the machines.

The request body is Beacon v1's (ADR-008) unchanged, and the route is served
at both ``/events`` (where v1 reporters post) and ``/api/events``, so a
machine wired to v1 reports to v2 after changing nothing but ``BEACON_URL``.

The answer is ``204 No Content``, unless the reporter opted in with the
``X-Beacon-Hook-Output`` header (a list of capabilities), the hook is one
that can carry an answer, and some contributor had something to say: then
``200`` with ``{"hook_output": {...}, "granted_tool"?: "..."}``. See
``beacon/hookout/compose.py``. v1 reporters never send that header, so they
always get 204.

Beacon keeps only the sessions that belong to a project. An event of a session
that does not exist yet is stored only if its git remote belongs to a project;
otherwise it is dropped (and answered 204, as if it had been stored): no
session, no event, no answer, no announcement. All that is kept of it is the
repository, in ``seen_remotes``, so the panel can offer it to a project. A
session that already exists keeps being updated, whether or not it still
belongs to a project.

Credential-shaped text in the event's message, transcript and tmux capture is
replaced by the secret scanner's marker before anything is stored or announced
(see ``_redacted``); the event itself is always kept.
"""

import json
import logging
from datetime import datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Header, HTTPException, Response, status
from pydantic import AfterValidator, AwareDatetime, BaseModel, Field, model_validator
from sqlalchemy import case, exists, func, literal, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import machines, projects
from beacon.api.deps import Db, SettingsDep
from beacon.auth.principals import Principal, authenticate_ingest
from beacon.clock import utcnow
from beacon.config import Settings
from beacon.domain.remotes import MAX_LENGTH, normalize_remote
from beacon.domain.sessions import announce
from beacon.domain.status import SessionStatus, status_for, turn_kind_for
from beacon.hookout.compose import HookContext, compose, parse_capabilities
from beacon.hookout.render import can_answer, response_body
from beacon.ingest.redaction import CAPTURE_LIMIT, MESSAGE_LIMIT, TURN_LIMIT, cut, redact_text
from beacon.models import AgentSession, Event, HookOutput, ProjectRepo

log = logging.getLogger(__name__)
router = APIRouter(tags=["ingest"])


def _truncate(limit: int) -> AfterValidator:
    # Truncate rather than reject: the reporter swallows every error so it
    # never breaks a hook, so a 422 would lose the event silently. `cut` ends
    # the text in "…", the same mark the reporter leaves.
    return AfterValidator(lambda text: cut(text, limit) if text is not None else None)


Message = Annotated[str | None, _truncate(MESSAGE_LIMIT)]


class TmuxCapture(BaseModel):
    target: str = Field(max_length=200)
    capture: Annotated[str, _truncate(CAPTURE_LIMIT)]


class TranscriptTurn(BaseModel):
    role: str = Field(max_length=32)
    text: str = Field(max_length=TURN_LIMIT)


# A machine's clock may be wrong. An event dated further ahead than this is
# treated as dated this far ahead, so one bad timestamp cannot make every later
# event look "older" for hours.
MAX_CLOCK_SKEW = timedelta(minutes=5)


def _without_nul(value: Any) -> Any:
    """``value`` with NUL characters removed from every string inside it."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {key: _without_nul(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_without_nul(item) for item in value]
    return value


def _drop_long_remote(url: str | None) -> str | None:
    return url if url is not None and len(url) <= MAX_LENGTH else None


class IngestEvent(BaseModel):
    """The ``POST /events`` body. Unknown fields are ignored (Pydantic's
    default), so a newer reporter sending extra fields still works."""

    # Postgres refuses NUL in text, and the reporter swallows errors, so a 500
    # would drop the event silently: strip the character instead.
    @model_validator(mode="before")
    @classmethod
    def _strip_nul(cls, data: Any) -> Any:
        return _without_nul(data)

    event_id: str = Field(min_length=1, max_length=200)
    machine: str = Field(min_length=1, max_length=200)
    tool: str = Field(min_length=1, max_length=64)
    session_id: str = Field(min_length=1, max_length=200)
    project: str | None = Field(default=None, max_length=500)
    cwd: str | None = Field(default=None, max_length=4096)
    hook_event_name: str | None = Field(default=None, max_length=64)
    # Sent only with PermissionRequest; used in Phase 2 to match a tool grant.
    tool_name: str | None = Field(default=None, max_length=200)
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
    # An over-long remote cannot be truncated (a prefix could normalise into
    # a different, valid repo), so it counts as "no remote".
    git_remote: Annotated[str | None, AfterValidator(_drop_long_remote)] = None
    git_branch: str | None = Field(default=None, max_length=255)
    git_head: str | None = Field(default=None, max_length=40)
    # Claude Code's Stop input: true when this Stop follows a Stop hook that
    # already kept the session going. Hook-output contributors use it to
    # avoid loops.
    stop_hook_active: bool = False


class HookAnswer(BaseModel):
    """The 200 body. ``hook_output`` is printed by the reporter as-is, after
    checking its shape; ``granted_tool`` is never printed."""

    hook_output: dict[str, Any]
    granted_tool: str | None = None


def _answer(body: str | None) -> Response:
    if body is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    return Response(content=body, media_type="application/json")


def _redacted(event: IngestEvent) -> IngestEvent:
    """``event`` with credential-shaped text in its message, transcript and
    tmux capture replaced by the scanner's marker.

    Every input is bounded (a message of 8000 characters, at most 40 turns
    of 4000, a capture of 4000) and the scanner is linear, so this costs a
    bounded amount of work per event. It never raises: a hook event is kept,
    never refused.
    """
    message = redact_text(event.message, MESSAGE_LIMIT) if event.message is not None else None
    transcript = (
        [
            turn.model_copy(update={"text": redact_text(turn.text, TURN_LIMIT)})
            for turn in event.transcript
        ]
        if event.transcript is not None
        else None
    )
    tmux = (
        event.tmux.model_copy(update={"capture": redact_text(event.tmux.capture, CAPTURE_LIMIT)})
        if event.tmux is not None
        else None
    )
    return event.model_copy(update={"message": message, "transcript": transcript, "tmux": tmux})


@router.post(
    "/events",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={200: {"model": HookAnswer, "description": "An answer for the hook"}},
)
async def ingest_event(
    event: IngestEvent,
    db: Db,
    settings: SettingsDep,
    authorization: Annotated[str | None, Header()] = None,
    x_beacon_hook_output: Annotated[str | None, Header()] = None,
) -> Response:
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

    # Only after authentication, so an anonymous POST cannot make the server
    # scan anything. From here on ``event`` holds only redacted text: nothing
    # below can store or announce what the hook sent as it was.
    event = _redacted(event)
    received_at = utcnow()
    new_status = status_for(event.hook_event_name, event.status)
    git_remote = normalize_remote(event.git_remote)
    # Resolved inside the upsert statement (a scalar subquery), not in a
    # separate one: a repo added or removed in between cannot leave the
    # session in the wrong project.
    project_id: Any = (
        select(ProjectRepo.project_id)
        .where(ProjectRepo.remote_url_normalized == git_remote)
        .scalar_subquery()
        if git_remote is not None
        else literal(None, AgentSession.project_id.type)
    )

    # 1. Create the session, or bring it up to date. An event that is *older*
    #    than what the session already shows (a late retry) leaves the
    #    session's state alone, but still counts as a sign of life; it is
    #    stored below either way.
    # The clamp keeps a clock running ahead from pinning the session's order.
    event_at = min(event.timestamp, received_at + MAX_CLOCK_SKEW)
    # A prompt or a final answer with something to say is the session's newest
    # "turn"; every other event (a tool call, a notification) is not.
    turn_kind = turn_kind_for(event.hook_event_name)
    is_turn = turn_kind is not None and bool(event.message and event.message.strip())
    session_values: dict[str, Any] = {
        "session_id": event.session_id,
        "machine": event.machine,
        "tool": event.tool,
        "project": event.project,
        "cwd": event.cwd,
        "status": new_status,
        "last_message": event.message,
        "first_seen_at": received_at,
        "last_event_at": event_at,
        "last_event_received_at": received_at,
        "git_remote": git_remote,
        "git_branch": event.git_branch,
        "git_head": event.git_head,
    }
    if is_turn:
        session_values["last_turn_kind"] = turn_kind
        session_values["last_turn_message"] = event.message
        session_values["last_turn_at"] = event_at
    # INSERT ... SELECT, not INSERT ... VALUES, to create a session only if it
    # belongs to a project. The SELECT has no FROM: it is one row of values
    # that exists only if the repo belongs to a project or the session already
    # does. A check in Python first ("is it linked? then insert") would race
    # with a repo added or removed in between; here the decision and the write
    # are one statement on one snapshot, like the project lookup above.
    # No row means nothing is inserted and ON CONFLICT is not reached, which is
    # why an existing session must make the SELECT yield its row too.
    columns = AgentSession.__table__.c
    one_row = select(
        *(literal(value, columns[name].type).label(name) for name, value in session_values.items()),
        project_id.label("project_id"),
    )
    session_exists = exists().where(AgentSession.session_id == event.session_id)
    if git_remote is not None:
        one_row = one_row.where(
            or_(exists().where(ProjectRepo.remote_url_normalized == git_remote), session_exists)
        )
    else:
        one_row = one_row.where(session_exists)
    upsert = insert(AgentSession).from_select([*session_values, "project_id"], one_row)
    excluded = upsert.excluded  # Postgres's name for the row we tried to insert

    # Each column takes the new value only if this event is not older than
    # what the session already shows; otherwise it keeps the current one.
    def if_newer(new: Any, current: Any) -> Any:
        return case((AgentSession.last_event_at <= excluded.last_event_at, new), else_=current)

    set_: dict[str, Any] = {
        column: if_newer(excluded[column], getattr(AgentSession, column))
        for column in ("project", "cwd", "status", "last_message", "last_event_at")
    }
    # The turn columns move together, and only for a turn event that is not
    # older than the stored turn (a session with no turn yet takes it). Any
    # other event leaves them alone.
    if is_turn:
        turn_is_newer = or_(
            AgentSession.last_turn_at.is_(None),
            AgentSession.last_turn_at <= excluded.last_turn_at,
        )
        for column in ("last_turn_kind", "last_turn_message", "last_turn_at"):
            set_[column] = case(
                (turn_is_newer, excluded[column]), else_=getattr(AgentSession, column)
            )
    # Liveness runs on receive time, whatever the event says about itself:
    # staleness and lease sweeps must not depend on a machine's clock.
    set_["last_event_received_at"] = func.greatest(
        AgentSession.last_event_received_at, excluded.last_event_received_at
    )
    # Git fields: an event without git info (an older reporter, a hook that
    # skipped the lookup) keeps what the session already has.
    for column in ("git_remote", "git_branch", "git_head"):
        current = getattr(AgentSession, column)
        set_[column] = if_newer(func.coalesce(excluded[column], current), current)
    # The project follows the remote: re-resolved whenever a remote is sent.
    set_["project_id"] = (
        if_newer(excluded.project_id, AgentSession.project_id)
        if git_remote is not None
        else AgentSession.project_id
    )
    claimed = (
        await db.execute(
            upsert.on_conflict_do_update(
                index_elements=[AgentSession.session_id],
                set_=set_,
                # Only the machine that owns the session: the owner check above
                # is a separate statement, so two machines posting the first event
                # of one session can race past it.
                where=AgentSession.machine == excluded.machine,
            ).returning(AgentSession.session_id, AgentSession.project_id)
        )
    ).one_or_none()
    if claimed is None:
        # Nothing written: either another machine owns the session, or this is
        # the first event of a session that belongs to no project.
        owner = await db.scalar(
            select(AgentSession.machine).where(AgentSession.session_id == event.session_id)
        )
        if owner is not None and owner != event.machine:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "session belongs to another machine")
        return await _drop_unlinked(db, principal, git_remote, event.cwd, received_at)
    if claimed.project_id is None and git_remote is not None:
        # An existing session that belongs to no project (its repo was removed
        # from the project, or the project deleted) still reports from a repo
        # worth offering. Before the event is stored, so a retried POST rolls
        # this back with the rest and counts once.
        await projects.record_seen_remote(db, git_remote, cwd=event.cwd, at=received_at)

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
        # A duplicate. Roll back step 1 too, so a retry changes nothing, and
        # replay whatever the first POST was answered: a retry must never
        # run the contributors again (a directive would be claimed twice).
        await db.rollback()
        # Only the same session on the same machine may replay: an event_id
        # reused by someone else must not leak the stored answer.
        stored_event = (
            await db.execute(
                select(Event.session_id, Event.machine, HookOutput.body)
                .outerjoin(HookOutput, HookOutput.event_id == Event.event_id)
                .where(Event.event_id == event.event_id)
            )
        ).one()
        if (stored_event.session_id, stored_event.machine) != (event.session_id, event.machine):
            raise HTTPException(
                status.HTTP_409_CONFLICT, "event_id already used by another session"
            )
        return _answer(stored_event.body)
    if principal.machine_id is not None:
        await machines.touch(db, principal.machine_id, received_at)

    # 3. The answer for the hook, composed and stored in the event's own
    #    transaction: a contributor's writes (claiming a directive, say)
    #    commit together with the stored answer, or not at all.
    body: str | None = None
    caps = parse_capabilities(x_beacon_hook_output)
    if caps and can_answer(event.tool, event.hook_event_name):
        body = await _compose_body(db, settings, principal, event, caps)
        db.add(HookOutput(event_id=event.event_id, body=body, created_at=received_at))

    # 4. Tell open panels. The notification is part of this transaction, so
    #    Postgres sends it only if the commit succeeds: a state the database
    #    does not hold is never announced.
    row = await db.get_one(AgentSession, event.session_id, populate_existing=True)
    await announce(db, row, settings)
    await db.commit()
    return _answer(body)


async def _drop_unlinked(
    db: AsyncSession,
    principal: Principal,
    git_remote: str | None,
    cwd: str | None,
    received_at: datetime,
) -> Response:
    """Answer the first event of a session that belongs to no project: it is
    not stored, but the reporter is told it was (a hook must never fail), the
    machine counts as alive, and the repository is remembered."""
    if git_remote is not None:
        await projects.record_seen_remote(db, git_remote, cwd=cwd, at=received_at)
    if principal.machine_id is not None:
        await machines.touch(db, principal.machine_id, received_at)
    await db.commit()
    return _answer(None)


async def _compose_body(
    db: AsyncSession,
    settings: Settings,
    principal: Principal,
    event: IngestEvent,
    caps: frozenset[str],
) -> str | None:
    """The serialised answer, or None for 204."""
    assert event.hook_event_name is not None  # can_answer() checked it
    # populate_existing: re-read the row the upsert just changed, instead
    # of an older copy SQLAlchemy may hold in its identity map.
    session_row = await db.get_one(AgentSession, event.session_id, populate_existing=True)
    ctx = HookContext(
        db=db,
        settings=settings,
        principal=principal,
        session=session_row,
        event_id=event.event_id,
        tool=event.tool,
        hook=event.hook_event_name,
        caps=caps,
        tool_name=event.tool_name,
        stop_hook_active=event.stop_hook_active,
    )
    result = await compose(ctx)
    if result is None:
        return None
    response = response_body(event.tool, result)
    # Serialised once and stored: a replay returns these exact bytes.
    return (
        json.dumps(response, ensure_ascii=False, separators=(",", ":"))
        if response is not None
        else None
    )
