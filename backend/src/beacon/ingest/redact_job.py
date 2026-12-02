"""Redact credential-shaped text in hook events stored before the ingest did.

The ingest redacts every new event (``beacon.ingest.redaction``). Rows stored
by an older Beacon, or before a scanner rule was added, may still hold such
text. This job rewrites them. It is never scheduled; run it by hand, as often
as you like:

    beacon-worker enqueue redact_stored_events

Each job handles one batch of rows in primary-key order and enqueues the next
batch with a cursor: no transaction holds more than one batch, and a run that
stops (a failed attempt, a restart) goes on from its last finished batch.
Sessions (``last_message`` and ``last_turn_message``) come first, then events (``message``, the
transcript turns and the tmux capture). Only rows whose text the scanner
changes are written, so a second run writes nothing. Each batch adds one
audit row with its counts in ``target``; the text itself is never logged or
audited.
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import audit
from beacon.auth.principals import SYSTEM
from beacon.ingest.redaction import MESSAGE_LIMIT, redact_capture, redact_text, redact_turns
from beacon.models import AgentSession, Event
from beacon.worker import jobs
from beacon.worker.registry import handler

KIND = "redact_stored_events"
AUDIT_ACTION = "events.redact_stored"
DEFAULT_BATCH_SIZE = 200
# An event can carry a transcript of up to 160k characters: the batch size
# bounds what one job holds in memory and scans in one go.
MAX_BATCH_SIZE = 1000


class Cursor(BaseModel):
    """The job's payload. Enqueued by hand it is ``{}`` (or only
    ``batch_size``); every later batch carries where the previous one stopped."""

    model_config = ConfigDict(extra="forbid")

    table: Literal["sessions", "events"] = "sessions"
    # The last primary key the previous batch saw; None starts the table.
    after: str | None = None
    batch_size: int = Field(default=DEFAULT_BATCH_SIZE, ge=1, le=MAX_BATCH_SIZE)


@handler(KIND, timeout=300)
async def redact_stored_events(db: AsyncSession, payload: dict[str, Any]) -> None:
    # A malformed payload raises here and the job fails: nothing is written.
    cursor = Cursor.model_validate(payload)
    if cursor.table == "sessions":
        keys, changed = await _redact_sessions(db, cursor)
    else:
        keys, changed = await _redact_events(db, cursor)

    counts = {"table": cursor.table, "scanned": len(keys), "changed": changed}
    audit.record(
        db,
        SYSTEM,
        AUDIT_ACTION,
        target=f"{cursor.table}: scanned {len(keys)}, changed {changed}",
        payload=counts,
    )

    following = _following(cursor, keys)
    if following is not None:
        await jobs.enqueue(db, KIND, following.model_dump())


def _following(cursor: Cursor, keys: list[str]) -> Cursor | None:
    """The next batch's cursor, or None when the run is complete."""
    if len(keys) == cursor.batch_size:  # a full batch: there may be more
        return cursor.model_copy(update={"after": keys[-1]})
    if cursor.table == "sessions":
        return Cursor(table="events", batch_size=cursor.batch_size)
    return None


async def _redact_sessions(db: AsyncSession, cursor: Cursor) -> tuple[list[str], int]:
    """(the session ids scanned, how many rows were rewritten)."""
    query = (
        select(AgentSession.session_id, AgentSession.last_message, AgentSession.last_turn_message)
        .order_by(AgentSession.session_id)
        .limit(cursor.batch_size)
    )
    if cursor.after is not None:
        query = query.where(AgentSession.session_id > cursor.after)
    rows = (await db.execute(query)).all()

    changed = 0
    for row in rows:
        rewrote = [
            await _redact_session_column(db, row.session_id, "last_message", row.last_message),
            await _redact_session_column(
                db, row.session_id, "last_turn_message", row.last_turn_message
            ),
        ]
        # A row counts once, however many of its columns were rewritten.
        if any(rewrote):
            changed += 1
    return [row.session_id for row in rows], changed


async def _redact_session_column(
    db: AsyncSession, session_id: str, column: str, text: str | None
) -> bool:
    """Rewrite one message column of a session if the scanner changes ``text``."""
    if text is None:
        return False
    clean = redact_text(text, MESSAGE_LIMIT)
    if clean == text:
        return False
    # Only while the message is still the one scanned: a newer event that
    # arrived meanwhile was redacted by the ingest, and must not be
    # replaced by this older message.
    rewritten = await db.scalar(
        update(AgentSession)
        .where(AgentSession.session_id == session_id, getattr(AgentSession, column) == text)
        .values({column: clean})
        .returning(AgentSession.session_id)
    )
    return rewritten is not None


async def _redact_events(db: AsyncSession, cursor: Cursor) -> tuple[list[str], int]:
    """(the event ids scanned, how many rows were rewritten)."""
    query = (
        select(Event.event_id, Event.message, Event.transcript, Event.tmux)
        .order_by(Event.event_id)
        .limit(cursor.batch_size)
    )
    if cursor.after is not None:
        query = query.where(Event.event_id > cursor.after)
    rows = (await db.execute(query)).all()

    changed = 0
    for row in rows:
        values: dict[str, Any] = {}
        if row.message is not None:
            message = redact_text(row.message, MESSAGE_LIMIT)
            if message != row.message:
                values["message"] = message
        if isinstance(row.transcript, list):
            transcript = redact_turns(row.transcript)
            if transcript != row.transcript:
                values["transcript"] = transcript
        if isinstance(row.tmux, dict):
            tmux = redact_capture(row.tmux)
            if tmux != row.tmux:
                values["tmux"] = tmux
        if values:
            # Events are never updated by anything else, so no guard is needed.
            await db.execute(update(Event).where(Event.event_id == row.event_id).values(values))
            changed += 1
    return [row.event_id for row in rows], changed
