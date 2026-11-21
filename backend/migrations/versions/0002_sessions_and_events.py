"""Sessions and the hook events that drive them.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Spelled out rather than imported from beacon.domain: a migration is a
# snapshot of the schema on the day it was written, and must keep producing
# that schema even after the application code moves on.
STATUSES = ("idle", "working", "waiting", "error", "done")


def _status() -> sa.Enum:
    # A fresh object per table: one Enum shared by two tables would try to
    # attach its CHECK constraint to both.
    return sa.Enum(
        *STATUSES, name="session_status", native_enum=False, create_constraint=True, length=16
    )


def _ts() -> sa.DateTime:
    return sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "sessions",
        sa.Column("session_id", sa.Text(), primary_key=True),
        sa.Column("machine", sa.Text(), nullable=False),
        sa.Column("tool", sa.Text(), nullable=False),
        sa.Column("project", sa.Text(), nullable=True),
        sa.Column("cwd", sa.Text(), nullable=True),
        sa.Column("status", _status(), nullable=False),
        sa.Column("last_message", sa.Text(), nullable=True),
        sa.Column("first_seen_at", _ts(), nullable=False),
        sa.Column("last_event_at", _ts(), nullable=False),
        sa.Column("last_event_received_at", _ts(), nullable=False),
        sa.Column("acked_at", _ts(), nullable=True),
    )
    op.create_index("ix_sessions_last_event_received_at", "sessions", ["last_event_received_at"])

    op.create_table(
        "events",
        sa.Column("event_id", sa.Text(), primary_key=True),
        sa.Column(
            "session_id",
            sa.Text(),
            sa.ForeignKey("sessions.session_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("machine", sa.Text(), nullable=False),
        sa.Column("tool", sa.Text(), nullable=False),
        sa.Column("hook_event_name", sa.Text(), nullable=True),
        sa.Column("status", _status(), nullable=False),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("permission_mode", sa.Text(), nullable=True),
        sa.Column("event_at", _ts(), nullable=False),
        sa.Column("received_at", _ts(), nullable=False),
        sa.Column("tmux", postgresql.JSONB(), nullable=True),
        sa.Column("transcript", postgresql.JSONB(), nullable=True),
    )
    op.create_index("ix_events_session_id_received_at", "events", ["session_id", "received_at"])


def downgrade() -> None:
    # Reverse order: events references sessions.
    op.drop_index("ix_events_session_id_received_at", table_name="events")
    op.drop_table("events")
    op.drop_index("ix_sessions_last_event_received_at", table_name="sessions")
    op.drop_table("sessions")
