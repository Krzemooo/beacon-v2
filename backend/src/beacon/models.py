"""ORM models: the tables Beacon stores.

Every change here needs an Alembic migration in ``migrations/versions/``.
The migration, not this file, is what creates the tables; the test
``test_models_match_migrations`` fails if the two drift apart.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from beacon.db import Base
from beacon.domain.status import SessionStatus
from beacon.domain.tasks import AssignmentOutcome, TaskStatus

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

task_status = Enum(
    TaskStatus,
    name="task_status",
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
    # Resolved from the git remote through project_repos; None while the repo
    # belongs to no project (the panel lists it as "unassigned").
    project_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("projects.project_id", ondelete="SET NULL")
    )
    # Normalised form only (github.com/owner/repo). The raw URL can carry a
    # token, so it is never stored.
    git_remote: Mapped[str | None] = mapped_column(Text)
    git_branch: Mapped[str | None] = mapped_column(Text)
    git_head: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("ix_sessions_last_event_received_at", "last_event_received_at"),
        Index("ix_sessions_project_id", "project_id"),
        Index(
            "ix_sessions_unassigned_remote",
            "git_remote",
            postgresql_where=text("project_id IS NULL"),
        ),
    )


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


class Project(Base):
    """A unit of work that sessions belong to, found through its git remotes."""

    __tablename__ = "projects"

    project_id: Mapped[str] = mapped_column(Text, primary_key=True)
    slug: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str] = mapped_column(Text)
    # Where this project's pages live in an external knowledge base, if any.
    kb_path: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(Timestamp)
    archived_at: Mapped[datetime | None] = mapped_column(Timestamp)

    __table_args__ = (CheckConstraint("slug ~ '^[a-z0-9][a-z0-9-]{0,62}$'", name="slug_format"),)


class ProjectRepo(Base):
    """One repository (normalised remote URL) mapped to the project it belongs to."""

    __tablename__ = "project_repos"

    # The primary key, so a repository belongs to at most one project.
    remote_url_normalized: Mapped[str] = mapped_column(Text, primary_key=True)
    project_id: Mapped[str] = mapped_column(
        Text, ForeignKey("projects.project_id", ondelete="CASCADE"), index=True
    )
    added_at: Mapped[datetime] = mapped_column(Timestamp)


class HookOutput(Base):
    """The answer Beacon gave to one event, stored so a retried POST gets the same bytes."""

    __tablename__ = "hook_outputs"

    event_id: Mapped[str] = mapped_column(
        Text, ForeignKey("events.event_id", ondelete="CASCADE"), primary_key=True
    )
    # The exact response body; None means the event was answered with 204.
    body: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(Timestamp, index=True)


class AuditEntry(Base):
    """One write anybody made, stamped with who made it. Append-only.

    The migration adds a trigger that rejects UPDATE and DELETE; the model
    cannot express that, so it lives only there.
    """

    __tablename__ = "audit"

    # Identity(): Postgres generates the number (GENERATED BY DEFAULT AS IDENTITY).
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    at: Mapped[datetime] = mapped_column(Timestamp, index=True)
    actor_kind: Mapped[str] = mapped_column(Text)
    actor_id: Mapped[str] = mapped_column(Text)
    # Dotted, for example "project.create".
    action: Mapped[str] = mapped_column(Text)
    target: Mapped[str | None] = mapped_column(Text, index=True)
    # SHA-256 of the canonical JSON payload: proves what was written without
    # keeping a copy of it.
    payload_digest: Mapped[str | None] = mapped_column(Text)
    outcome: Mapped[str] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint(
            "actor_kind IN ('human', 'machine', 'session', 'orchestrator', 'policy', "
            "'agent_conn', 'system')",
            name="actor_kind",
        ),
        CheckConstraint("outcome IN ('ok', 'denied', 'error')", name="outcome"),
    )


class Job(Base):
    """A unit of background work for the worker process.

    Jobs are rows, claimed with SELECT ... FOR UPDATE SKIP LOCKED, so no
    message broker is needed.
    """

    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    kind: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # Set for periodic jobs ("periodic:<name>:<slot>") so two workers never
    # schedule the same run twice.
    dedupe_key: Mapped[str | None] = mapped_column(Text)
    run_after: Mapped[datetime] = mapped_column(Timestamp)
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(Integer, server_default=text("5"))
    # How long one attempt may run. NULL: the kind's default, else the setting.
    timeout_seconds: Mapped[float | None] = mapped_column(Float)
    # A claimed job is locked until this time; past it, another worker may retry it.
    locked_until: Mapped[datetime | None] = mapped_column(Timestamp)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(Timestamp)
    finished_at: Mapped[datetime | None] = mapped_column(Timestamp)
    failed_at: Mapped[datetime | None] = mapped_column(Timestamp)

    __table_args__ = (
        UniqueConstraint("dedupe_key"),
        Index(
            "ix_jobs_due",
            "run_after",
            postgresql_where=text("finished_at IS NULL AND failed_at IS NULL"),
        ),
        CheckConstraint("timeout_seconds > 0", name="timeout_positive"),
    )


class WorkerHeartbeat(Base):
    """When a worker last showed a sign of life: one row, overwritten.

    The workers write it directly, not through the jobs queue, so it stays
    fresh while a long job keeps the queue waiting.
    """

    __tablename__ = "worker_heartbeat"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    seen_at: Mapped[datetime] = mapped_column(Timestamp)

    __table_args__ = (CheckConstraint("id = 1", name="single_row"),)


# --- the Board (tasks, leases, directives, tool grants) -----------------------

# The actor kinds of PLAN-004 §2.3, the same list as the audit table's CHECK.
ACTOR_KINDS_SQL = (
    "('human', 'machine', 'session', 'orchestrator', 'policy', 'agent_conn', 'system')"
)


def _in(values: list[str]) -> str:
    return "(" + ", ".join(f"'{value}'" for value in values) + ")"


class Task(Base):
    """A piece of work on the board, waiting for or held by a session."""

    __tablename__ = "tasks"

    task_id: Mapped[str] = mapped_column(Text, primary_key=True)
    title: Mapped[str] = mapped_column(Text)
    # At most 6,000 characters, so a framed brief fits Claude Code's
    # 10,000-character context budget.
    brief: Mapped[str] = mapped_column(Text)
    # Only sessions of this project may take the task (None: any project).
    project_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("projects.project_id", ondelete="SET NULL")
    )
    # Only sessions on this machine (its name, as in sessions.machine).
    machine: Mapped[str | None] = mapped_column(Text)
    status: Mapped[TaskStatus] = mapped_column(task_status)
    priority: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    # RESTRICT: a task others depend on cannot disappear under them.
    depends_on: Mapped[str | None] = mapped_column(
        Text, ForeignKey("tasks.task_id", ondelete="RESTRICT")
    )
    acceptance: Mapped[str | None] = mapped_column(Text)
    # How many times the task was assigned (an undelivered brief is refunded).
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(Integer, server_default=text("3"))
    # The tool allowlist: a sorted list of exact tool names, or None. [] and
    # None differ: [] means someone decided to grant nothing.
    permitted_tools: Mapped[list[str] | None] = mapped_column(JSONB)
    result: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(Timestamp)
    updated_at: Mapped[datetime] = mapped_column(Timestamp)
    created_by_kind: Mapped[str] = mapped_column(Text)
    created_by_id: Mapped[str] = mapped_column(Text)

    __table_args__ = (
        # The board's order: best work first, then FIFO.
        Index("ix_tasks_board", "status", text("priority DESC"), "created_at"),
        CheckConstraint("max_attempts >= 1", name="max_attempts_positive"),
        CheckConstraint("attempts >= 0", name="attempts_not_negative"),
        CheckConstraint(f"created_by_kind IN {ACTOR_KINDS_SQL}", name="created_by_kind"),
    )


class Assignment(Base):
    """One attempt: a task leased to one session. ``released_at IS NULL``
    is what "live" means.

    There is no stored lease expiry: it is computed as
    ``greatest(claimed_at, session.last_event_received_at) + stale_after``,
    so a session that keeps reporting keeps its lease.
    """

    __tablename__ = "assignments"

    assignment_id: Mapped[str] = mapped_column(Text, primary_key=True)
    task_id: Mapped[str] = mapped_column(Text, ForeignKey("tasks.task_id", ondelete="CASCADE"))
    session_id: Mapped[str] = mapped_column(
        Text, ForeignKey("sessions.session_id", ondelete="CASCADE")
    )
    machine: Mapped[str] = mapped_column(Text)
    claimed_at: Mapped[datetime] = mapped_column(Timestamp)
    # When the brief reached the session (None while it is pending, and
    # always None when directives are switched off).
    delivered_at: Mapped[datetime | None] = mapped_column(Timestamp)
    released_at: Mapped[datetime | None] = mapped_column(Timestamp)
    outcome: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("ix_assignments_task_id", "task_id"),
        # At most one live lease per task, and at most one live task per
        # session: the database enforces both, so two concurrent assigns
        # cannot both win, and a tool grant is never ambiguous.
        Index(
            "uq_assignments_live_task",
            "task_id",
            unique=True,
            postgresql_where=text("released_at IS NULL"),
        ),
        Index(
            "uq_assignments_live_session",
            "session_id",
            unique=True,
            postgresql_where=text("released_at IS NULL"),
        ),
        CheckConstraint(f"outcome IN {_in([o.value for o in AssignmentOutcome])}", name="outcome"),
    )


class Directive(Base):
    """The outbox: one message for one session, delivered at most once, on
    the response to one of its hooks."""

    __tablename__ = "directives"

    directive_id: Mapped[str] = mapped_column(Text, primary_key=True)
    session_id: Mapped[str] = mapped_column(
        Text, ForeignKey("sessions.session_id", ondelete="CASCADE")
    )
    task_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("tasks.task_id", ondelete="CASCADE")
    )
    assignment_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("assignments.assignment_id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(Text)
    # Rebuilt by the kind's validator: only the fields the kind defines.
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(Timestamp)
    created_by_kind: Mapped[str] = mapped_column(Text)
    created_by_id: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(Timestamp)
    delivered_at: Mapped[datetime | None] = mapped_column(Timestamp)
    # Unique: one event carries at most one directive, and a retried event
    # finds the directive it already carried.
    delivered_event_id: Mapped[str | None] = mapped_column(Text, unique=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(Timestamp)

    __table_args__ = (
        # Keeps the lookup on every carrying hook cheap: only pending rows.
        Index(
            "ix_directives_pending",
            "session_id",
            "created_at",
            postgresql_where=text("delivered_at IS NULL AND cancelled_at IS NULL"),
        ),
        Index("ix_directives_task_id", "task_id"),
        CheckConstraint("kind IN ('assign_task', 'withdraw_task')", name="kind"),
        CheckConstraint(f"created_by_kind IN {ACTOR_KINDS_SQL}", name="created_by_kind"),
    )


class ToolGrant(Base):
    """Permission for a session to skip the prompt for one named tool, for
    a short time, while it holds one particular assignment. Allow-only."""

    __tablename__ = "tool_grants"

    grant_id: Mapped[str] = mapped_column(Text, primary_key=True)
    assignment_id: Mapped[str] = mapped_column(
        Text, ForeignKey("assignments.assignment_id", ondelete="CASCADE")
    )
    tool: Mapped[str] = mapped_column(Text)
    granted_at: Mapped[datetime] = mapped_column(Timestamp)
    expires_at: Mapped[datetime] = mapped_column(Timestamp)
    granted_by_kind: Mapped[str] = mapped_column(Text)
    granted_by_id: Mapped[str] = mapped_column(Text)
    revoked_at: Mapped[datetime | None] = mapped_column(Timestamp)
    # Why it exists: created with the assignment, or by answer_permission.
    reason: Mapped[str] = mapped_column(Text)

    __table_args__ = (
        Index(
            "ix_tool_grants_live",
            "assignment_id",
            "tool",
            postgresql_where=text("revoked_at IS NULL"),
        ),
        CheckConstraint("reason IN ('assignment', 'answer_permission')", name="reason"),
        CheckConstraint("expires_at > granted_at", name="expires_after_granted"),
        CheckConstraint(f"granted_by_kind IN {ACTOR_KINDS_SQL}", name="granted_by_kind"),
    )
