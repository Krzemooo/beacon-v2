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
BACKFILL = """
UPDATE sessions
SET last_turn_kind = CASE newest.hook_event_name
                         WHEN 'UserPromptSubmit' THEN 'prompt'
                         ELSE 'finished'
                     END,
    last_turn_message = newest.message,
    last_turn_at = newest.event_at
FROM (
    -- DISTINCT ON keeps the first row per session in the ORDER BY: the newest.
    -- event_id breaks a tie between two events with the same timestamp.
    SELECT DISTINCT ON (session_id) session_id, hook_event_name, message, event_at
    FROM events
    WHERE hook_event_name IN ('UserPromptSubmit', 'Stop')
      AND message ~ '\\S'
    ORDER BY session_id, event_at DESC, event_id DESC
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
