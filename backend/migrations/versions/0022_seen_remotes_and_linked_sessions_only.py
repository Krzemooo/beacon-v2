"""Keep only the sessions that belong to a project.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-05

From this version on, ingest stores a session only when its git remote belongs
to a project. What is left of the rest is ``seen_remotes``: one row per
repository that sent events while no project owned it, so the panel can still
offer the repository ("Unassigned repos") without keeping its sessions.

The upgrade moves the existing data over, then purges it:

1. creates ``seen_remotes`` and fills it from the sessions that belong to no
   project and have a remote (events counted per remote, newest cwd as the
   example);
2. puts the tasks that such a session held back in the queue. The foreign key
   below deletes their assignments, and a task in a held state without a live
   assignment would be stuck for good;
3. deletes the embedded transcript windows of those sessions: they are derived
   from the events deleted next, and ``search_history`` would go on quoting them;
4. deletes every session with ``project_id IS NULL``. Their events (and the
   stored hook outputs of those events), assignments (and, through them, tool
   grants), and directives go with them (``ON DELETE CASCADE``). Nothing else
   has a foreign key to ``sessions``: ledger entries and agent actions only
   store the session id as text and keep it.

The downgrade drops ``seen_remotes``. The purged sessions are not coming back:
it is data this migration deleted on purpose.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Spelled out, not imported: a migration is a snapshot of the schema on the
# day it was written.
SEED_SEEN_REMOTES = """
INSERT INTO seen_remotes
    (remote_url_normalized, first_seen_at, last_seen_at, event_count, example_cwd)
SELECT s.git_remote,
       min(s.first_seen_at),
       max(s.last_event_received_at),
       coalesce(sum(e.n), 0),
       (array_agg(s.cwd ORDER BY s.last_event_received_at DESC)
            FILTER (WHERE s.cwd IS NOT NULL))[1]
  FROM sessions s
  LEFT JOIN (SELECT session_id, count(*) AS n FROM events GROUP BY session_id) e
         ON e.session_id = s.session_id
 WHERE s.project_id IS NULL AND s.git_remote IS NOT NULL
 GROUP BY s.git_remote
"""

REQUEUE_HELD_TASKS = """
UPDATE tasks
   SET status = 'queued', updated_at = now()
 WHERE status IN ('assigned', 'in_progress', 'blocked')
   AND task_id IN (SELECT a.task_id
                     FROM assignments a
                     JOIN sessions s ON s.session_id = a.session_id
                    WHERE a.released_at IS NULL AND s.project_id IS NULL)
"""

DELETE_TRANSCRIPT_WINDOWS = """
DELETE FROM embeddings
 WHERE source_kind = 'transcript_window'
   AND session_id IN (SELECT session_id FROM sessions WHERE project_id IS NULL)
"""

DELETE_UNLINKED_SESSIONS = "DELETE FROM sessions WHERE project_id IS NULL"


def upgrade() -> None:
    op.create_table(
        "seen_remotes",
        sa.Column("remote_url_normalized", sa.Text(), primary_key=True),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("event_count", sa.BigInteger(), nullable=False),
        sa.Column("example_cwd", sa.Text(), nullable=True),
    )
    op.execute(SEED_SEEN_REMOTES)
    op.execute(REQUEUE_HELD_TASKS)
    op.execute(DELETE_TRANSCRIPT_WINDOWS)
    op.execute(DELETE_UNLINKED_SESSIONS)


def downgrade() -> None:
    op.drop_table("seen_remotes")
