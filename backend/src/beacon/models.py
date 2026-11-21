"""ORM models: the tables Beacon stores.

Every change here needs an Alembic migration in ``migrations/versions/``.
The migration, not this file, is what creates the tables; the test
``test_models_match_migrations`` fails if the two drift apart.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Enum, ForeignKey, Index, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from beacon.db import Base
from beacon.domain.status import SessionStatus

# Stored as short text ("idle", "working", ...) with a CHECK constraint, not
# as a native Postgres ENUM type: adding a value to a native enum needs
# special migration handling, a CHECK constraint is just replaced.
# values_callable stores the values ("idle"), not the member names ("IDLE").
session_status = Enum(
    SessionStatus,
    name="session_status",
    native_enum=False,
    create_constraint=True,
    length=16,
    values_callable=lambda enum: [member.value for member in enum],
)

# timezone=True maps to Postgres `timestamptz`. Every timestamp Beacon stores
# is timezone-aware; naive datetimes are a classic source of off-by-an-hour bugs.
Timestamp = DateTime(timezone=True)


class AgentSession(Base):
    """One coding-agent session (one Claude Code conversation) on one machine.

    Named AgentSession, not Session, because SQLAlchemy's own ``Session`` is
    imported in the same modules and the two would be easy to confuse.
    """

    __tablename__ = "sessions"

    session_id: Mapped[str] = mapped_column(Text, primary_key=True)
    machine: Mapped[str] = mapped_column(Text)
    tool: Mapped[str] = mapped_column(Text)
    project: Mapped[str | None] = mapped_column(Text)
    cwd: Mapped[str | None] = mapped_column(Text)
    status: Mapped[SessionStatus] = mapped_column(session_status)
    # The newest event's message ("Waiting for permission to use Bash", ...).
    last_message: Mapped[str | None] = mapped_column(Text)
    first_seen_at: Mapped[datetime] = mapped_column(Timestamp)
    # The reporter's clock: orders events from one machine.
    last_event_at: Mapped[datetime] = mapped_column(Timestamp)
    # Beacon's clock: drives staleness, immune to a machine's clock skew.
    last_event_received_at: Mapped[datetime] = mapped_column(Timestamp)
    # Set by "acknowledge"; silences the alert until the next event.
    acked_at: Mapped[datetime | None] = mapped_column(Timestamp)

    __table_args__ = (Index("ix_sessions_last_event_received_at", "last_event_received_at"),)


class Event(Base):
    """One hook firing, as the reporter sent it. Append-only."""

    __tablename__ = "events"

    # Chosen by the reporter (a UUID). Being the primary key is what makes a
    # retried POST harmless: the second insert conflicts and is skipped.
    event_id: Mapped[str] = mapped_column(Text, primary_key=True)
    session_id: Mapped[str] = mapped_column(
        Text, ForeignKey("sessions.session_id", ondelete="CASCADE")
    )
    machine: Mapped[str] = mapped_column(Text)
    tool: Mapped[str] = mapped_column(Text)
    hook_event_name: Mapped[str | None] = mapped_column(Text)
    status: Mapped[SessionStatus] = mapped_column(session_status)
    message: Mapped[str | None] = mapped_column(Text)
    permission_mode: Mapped[str | None] = mapped_column(Text)
    event_at: Mapped[datetime] = mapped_column(Timestamp)
    received_at: Mapped[datetime] = mapped_column(Timestamp)
    # Optional context, only sent by machines that opted in. JSONB because it
    # is written and read with its event and never queried across rows.
    tmux: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    transcript: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)

    __table_args__ = (Index("ix_events_session_id_received_at", "session_id", "received_at"),)


class Machine(Base):
    """A machine enrolled through the panel, with its own reporter token."""

    __tablename__ = "machines"

    machine_id: Mapped[str] = mapped_column(Text, primary_key=True)
    # The name events must carry in their `machine` field.
    name: Mapped[str] = mapped_column(Text)
    hostname: Mapped[str | None] = mapped_column(Text)
    token_hash: Mapped[str] = mapped_column(Text, unique=True)
    enrolled_at: Mapped[datetime] = mapped_column(Timestamp)
    last_seen_at: Mapped[datetime | None] = mapped_column(Timestamp)
    revoked_at: Mapped[datetime | None] = mapped_column(Timestamp)

    __table_args__ = (
        # One live machine per name; revoked ones keep their name for history.
        # A "partial" index: it only covers rows matching the WHERE.
        Index(
            "uq_machines_live_name",
            "name",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )


class Enrollment(Base):
    """A single-use invitation for one new machine."""

    __tablename__ = "enrollments"

    enrollment_id: Mapped[str] = mapped_column(Text, primary_key=True)
    token_hash: Mapped[str] = mapped_column(Text, unique=True)
    created_at: Mapped[datetime] = mapped_column(Timestamp)
    expires_at: Mapped[datetime] = mapped_column(Timestamp)
    used_at: Mapped[datetime | None] = mapped_column(Timestamp)
    machine_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("machines.machine_id", ondelete="SET NULL")
    )
