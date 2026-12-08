"""Redact credential-shaped text in hook events, and in the retrieval memory
cut from them, stored before the ingest did.

The ingest redacts every new event (``beacon.ingest.redaction``). Rows stored
by an older Beacon, or before a scanner rule was added, may still hold such
text. This job rewrites them. It is never scheduled; run it by hand, as often
as you like:

    beacon-worker enqueue redact_stored_events

Each job handles one batch of rows in primary-key order and enqueues the next
batch with a cursor: no transaction holds more than one batch, and a run that
stops (a failed attempt, a restart) goes on from its last finished batch.
Sessions (``last_message`` and ``last_turn_message``) come first, then events (``message``, the
transcript turns and the tmux capture), then the memory chunks that
``search_history`` searches (``embeddings.content``, whatever their source:
transcripts, tasks, ledger entries, chat summaries, KB pages). A chunk whose
text changes gets the new text's SHA and loses its embedding, which was made
from the old text: the embedding backlog embeds it again. A chunk whose new
text is already stored as another chunk of the same kind is deleted instead,
as the enqueue would have skipped it (one text per kind).

Only rows whose text the scanner changes are written, so a second run writes
nothing. Each batch adds one audit row with its counts in ``target`` (for
chunks also how many duplicates were deleted); the text itself is never
logged or audited.
"""

import sys
from collections import Counter
from dataclasses import dataclass
from typing import Any, Literal, Self, assert_never

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import audit
from beacon.auth.principals import SYSTEM
from beacon.ingest.redaction import MESSAGE_LIMIT, redact_capture, redact_text, redact_turns
from beacon.models import AgentSession, Embedding, Event
from beacon.retrieval import chunk
from beacon.worker import jobs
from beacon.worker.registry import handler

KIND = "redact_stored_events"
AUDIT_ACTION = "events.redact_stored"
DEFAULT_BATCH_SIZE = 200
# An event can carry a transcript of up to 160k characters: the batch size
# bounds what one job holds in memory and scans in one go.
MAX_BATCH_SIZE = 1000
# A memory chunk is never cut: its source was bounded when it was cut into
# chunks, and a cut would drop text that search should still find. No
# redacted chunk comes near this length.
CHUNK_LIMIT = sys.maxsize

ChunkOutcome = Literal["changed", "deleted", "gone"]


class Cursor(BaseModel):
    """The job's payload. Enqueued by hand it is ``{}`` (or only
    ``batch_size``); every later batch carries where the previous one stopped."""

    model_config = ConfigDict(extra="forbid")

    table: Literal["sessions", "events", "embeddings"] = "sessions"
    # The last primary key the previous batch saw; None starts the table.
    # A chunk's key is an integer, carried as text like the others.
    after: str | None = None
    batch_size: int = Field(default=DEFAULT_BATCH_SIZE, ge=1, le=MAX_BATCH_SIZE)

    @model_validator(mode="after")
    def _chunk_key_is_a_number(self) -> Self:
        if self.table == "embeddings" and self.after is not None and not self.after.isdecimal():
            raise ValueError("an embeddings cursor is a chunk id")
        return self


@dataclass(frozen=True, slots=True)
class Batch:
    """What one batch did: the keys it scanned, in order, and how many rows it
    rewrote. ``deleted`` (duplicate chunks removed) is counted for the memory
    only, so the other tables' audit rows read as they always have."""

    keys: list[str]
    changed: int
    deleted: int | None = None


@handler(KIND, timeout=300)
async def redact_stored_events(db: AsyncSession, payload: dict[str, Any]) -> None:
    # A malformed payload raises here and the job fails: nothing is written.
    cursor = Cursor.model_validate(payload)
    match cursor.table:
        case "sessions":
            batch = await _redact_sessions(db, cursor)
        case "events":
            batch = await _redact_events(db, cursor)
        case "embeddings":
            batch = await _redact_chunks(db, cursor)
        case _:
            assert_never(cursor.table)

    tallies = {"scanned": len(batch.keys), "changed": batch.changed}
    if batch.deleted is not None:
        tallies["deleted"] = batch.deleted
    audit.record(
        db,
        SYSTEM,
        AUDIT_ACTION,
        target=f"{cursor.table}: " + ", ".join(f"{name} {n}" for name, n in tallies.items()),
        payload={"table": cursor.table, **tallies},
    )

    following = _following(cursor, batch.keys)
    if following is not None:
        await jobs.enqueue(db, KIND, following.model_dump())


def _following(cursor: Cursor, keys: list[str]) -> Cursor | None:
    """The next batch's cursor, or None when the run is complete."""
    if len(keys) == cursor.batch_size:  # a full batch: there may be more
        return cursor.model_copy(update={"after": keys[-1]})
    if cursor.table == "sessions":
        return Cursor(table="events", batch_size=cursor.batch_size)
    if cursor.table == "events":
        return Cursor(table="embeddings", batch_size=cursor.batch_size)
    return None


async def _redact_sessions(db: AsyncSession, cursor: Cursor) -> Batch:
    """The session ids scanned and how many rows were rewritten."""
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
    return Batch([row.session_id for row in rows], changed)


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


async def _redact_events(db: AsyncSession, cursor: Cursor) -> Batch:
    """The event ids scanned and how many rows were rewritten."""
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
    return Batch([row.event_id for row in rows], changed)


async def _redact_chunks(db: AsyncSession, cursor: Cursor) -> Batch:
    """The memory chunk ids scanned, how many chunks were rewritten and how
    many were deleted as duplicates."""
    query = (
        select(Embedding.id, Embedding.source_kind, Embedding.content, Embedding.content_sha256)
        .order_by(Embedding.id)
        .limit(cursor.batch_size)
    )
    if cursor.after is not None:
        query = query.where(Embedding.id > int(cursor.after))
    rows = (await db.execute(query)).all()

    # Counter starts every outcome at 0, so an outcome that never happened reads as 0.
    outcomes: Counter[ChunkOutcome] = Counter()
    for row in rows:
        clean = redact_text(row.content, CHUNK_LIMIT)
        if clean == row.content:
            continue
        outcome = await _rewrite_chunk(
            db, chunk_id=row.id, kind=row.source_kind, old_sha=row.content_sha256, clean=clean
        )
        outcomes[outcome] += 1
    return Batch([str(row.id) for row in rows], outcomes["changed"], outcomes["deleted"])


async def _rewrite_chunk(
    db: AsyncSession, *, chunk_id: int, kind: str, old_sha: str, clean: str
) -> ChunkOutcome:
    """Store a chunk's redacted text, or delete the chunk when another chunk
    of its kind already holds that text."""
    sha = chunk.sha256(clean)
    # Only while the chunk still holds the text scanned: one that an enqueue
    # replaced meanwhile is "gone" and left alone.
    still_scanned = (Embedding.id == chunk_id, Embedding.content_sha256 == old_sha)
    twin = await db.scalar(
        select(Embedding.id).where(Embedding.source_kind == kind, Embedding.content_sha256 == sha)
    )
    if twin is not None:
        # ``uq_embeddings_source_kind`` allows one row per text and kind, and
        # the enqueue keeps the one stored first: so does this.
        deleted = await db.scalar(delete(Embedding).where(*still_scanned).returning(Embedding.id))
        return "deleted" if deleted is not None else "gone"
    # The vector was made from the old text: cleared, the embedding backlog
    # embeds the new text. A chunk the backlog is embedding right now is
    # locked (FOR UPDATE); this waits for it and then clears that vector too.
    # An enqueue storing the same text between the check above and this
    # update fails the job on the unique constraint; its retry finds the twin.
    rewritten = await db.scalar(
        update(Embedding)
        .where(*still_scanned)
        .values(
            content=clean, content_sha256=sha, embedding=None, embed_model=None, embedded_at=None
        )
        .returning(Embedding.id)
    )
    return "changed" if rewritten is not None else "gone"
