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
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Spelled out, not imported: a migration is a snapshot of the schema on the
# day it was written.
#
# ``events.event_at`` is the reporter's own clock, unclamped. The ingest stores
# ``last_turn_at`` clamped to five minutes past receipt (MAX_CLOCK_SKEW in
# api/events.py), so the backfill clamps the same way: an unclamped time from a
# clock running ahead would make every later live turn look older and pin the
# backfilled one. On a tie the event received last wins, as at ingest, where
# the later upsert replaces a turn with the same time; event_id only makes the
# pick deterministic.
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
    ORDER BY session_id, turn_at DESC, received_at DESC, event_id DESC
) AS newest
WHERE sessions.session_id = newest.session_id
"""


def upgrade() -> None:
    op.add_column("sessions", sa.Column("last_turn_kind", sa.Text(), nullable=True))
    op.add_column("sessions", sa.Column("last_turn_message", sa.Text(), nullable=True))
    op.add_column("sessions", sa.Column("last_turn_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        op.f("ck_sessions_last_turn_kind"),
        "sessions",
        "last_turn_kind IS NULL OR last_turn_kind IN ('prompt', 'finished')",
    )
    op.execute(BACKFILL)


def downgrade() -> None:
    op.drop_constraint(op.f("ck_sessions_last_turn_kind"), "sessions", type_="check")
    op.drop_column("sessions", "last_turn_at")
    op.drop_column("sessions", "last_turn_message")
    op.drop_column("sessions", "last_turn_kind")
