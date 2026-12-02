"""The newest prompt or final answer of a session.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-01

``sessions.last_message`` is the message of the newest event, which is mostly
a tool call. These three columns remember the newest *turn* instead: a
prompt (``UserPromptSubmit``) or a final answer (``Stop``), whichever came
last, with the event's own timestamp for ordering.

The upgrade fills them from the stored events, so the monitor is right for
sessions that are already running: per session, the newest event of those two
hooks whose message is not blank. A session without such an event keeps NULLs.

The upgrade runs in two steps. The schema step (columns and CHECK) is short
but locks ``sessions`` exclusively, and that lock lasts until its transaction
commits. So it commits first, and the backfill then runs in batches of
sessions, each batch its own short statement: a large ``events`` table never
keeps ``sessions`` locked. Alembic stamps 0018 only after the last batch, so
a run that fails half-way is simply run again on the next start: the schema
step is guarded with ``IF NOT EXISTS`` and a batch only fills sessions whose
``last_turn_at`` is still NULL, so the second run resumes where the first
stopped and ends in the same state.
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import text
from sqlalchemy.engine import Connection

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Sessions per backfill batch: each batch is one UPDATE over these sessions'
# events, found through ix_events_session_id_received_at.
BATCH_SIZE = 500

# Spelled out, not imported: a migration is a snapshot of the schema on the
# day it was written. A DO block because ADD CONSTRAINT has no IF NOT EXISTS.
ADD_COLUMNS = """
ALTER TABLE sessions
    ADD COLUMN IF NOT EXISTS last_turn_kind TEXT,
    ADD COLUMN IF NOT EXISTS last_turn_message TEXT,
    ADD COLUMN IF NOT EXISTS last_turn_at TIMESTAMP WITH TIME ZONE
"""
ADD_CHECK = """
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'sessions'::regclass AND conname = 'ck_sessions_last_turn_kind'
    ) THEN
        ALTER TABLE sessions ADD CONSTRAINT ck_sessions_last_turn_kind
            CHECK (last_turn_kind IS NULL OR last_turn_kind IN ('prompt', 'finished'));
    END IF;
END
$$
"""

# The next batch: keyset pagination on the primary key, so each batch starts
# where the last one ended without counting the rows before it. Sessions that
# already have a turn (filled by a previous run, or by a live ingest) are
# skipped.
FIRST_BATCH = """
SELECT session_id FROM sessions
WHERE last_turn_at IS NULL
ORDER BY session_id
LIMIT :size
"""
NEXT_BATCH = """
SELECT session_id FROM sessions
WHERE last_turn_at IS NULL AND session_id > :after
ORDER BY session_id
LIMIT :size
"""

# ``events.event_at`` is the reporter's own clock, unclamped. The ingest stores
# ``last_turn_at`` clamped to five minutes past receipt (MAX_CLOCK_SKEW in
# api/events.py), so the backfill clamps the same way: an unclamped time from a
# clock running ahead would make every later live turn look older and pin the
# backfilled one. On a tie the event received last wins, as at ingest, where
# the later upsert replaces a turn with the same time; event_id only makes the
# pick deterministic.
#
# The final ``last_turn_at IS NULL`` never overwrites a turn written meanwhile:
# if a live ingest updates the row while this statement waits for it, Postgres
# re-checks the condition on the new row and skips it.
BACKFILL = """
UPDATE sessions
SET last_turn_kind = CASE newest.hook_event_name
                         WHEN 'UserPromptSubmit' THEN 'prompt'
                         ELSE 'finished'
                     END,
    last_turn_message = newest.message,
    last_turn_at = newest.turn_at
FROM (
    -- DISTINCT ON keeps the first row per session in the ORDER BY: the newest.
    SELECT DISTINCT ON (session_id) session_id, hook_event_name, message,
           LEAST(event_at, received_at + interval '5 minutes') AS turn_at
    FROM events
    WHERE hook_event_name IN ('UserPromptSubmit', 'Stop')
      AND message ~ '\\S'
      {events_in_batch}
    ORDER BY session_id, turn_at DESC, received_at DESC, event_id DESC
) AS newest
WHERE sessions.session_id = newest.session_id
  AND sessions.last_turn_at IS NULL
  {sessions_in_batch}
"""
# One batch. The session ids restrict both sides: the events through
# ix_events_session_id_received_at, the sessions through their primary key
# (without it Postgres reads every session to join them with the batch).
BACKFILL_BATCH = BACKFILL.format(
    events_in_batch="AND events.session_id = ANY(:ids)",
    sessions_in_batch="AND sessions.session_id = ANY(:ids)",
)
BACKFILL_ALL = BACKFILL.format(events_in_batch="", sessions_in_batch="")


def upgrade() -> None:
    op.execute(ADD_COLUMNS)
    op.execute(ADD_CHECK)
    if op.get_context().as_sql:
        # `alembic upgrade --sql` writes a script and reads nothing back, so
        # it cannot page through sessions: it emits the backfill as one
        # statement for whoever runs the script.
        op.execute(BACKFILL_ALL)
        return
    # Commits everything migrated so far in this run (the schema step above, and
    # any earlier pending revision), which releases the lock on sessions, and
    # runs the block in autocommit mode: every statement is its own transaction.
    with op.get_context().autocommit_block():
        _backfill_in_batches(op.get_bind())


def _backfill_in_batches(bind: Connection) -> None:
    after: str | None = None
    while True:
        if after is None:
            batch = bind.execute(text(FIRST_BATCH), {"size": BATCH_SIZE})
        else:
            batch = bind.execute(text(NEXT_BATCH), {"size": BATCH_SIZE, "after": after})
        session_ids = list(batch.scalars())
        if not session_ids:
            return
        _backfill_batch(bind, session_ids)
        after = session_ids[-1]


def _backfill_batch(bind: Connection, session_ids: list[str]) -> None:
    bind.execute(text(BACKFILL_BATCH), {"ids": session_ids})


def downgrade() -> None:
    op.execute("ALTER TABLE sessions DROP CONSTRAINT IF EXISTS ck_sessions_last_turn_kind")
    op.execute(
        "ALTER TABLE sessions DROP COLUMN IF EXISTS last_turn_at, "
        "DROP COLUMN IF EXISTS last_turn_message, DROP COLUMN IF EXISTS last_turn_kind"
    )
