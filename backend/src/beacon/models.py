"""ORM models: the tables Beacon stores.

Every change here needs an Alembic migration in ``migrations/versions/``.
The migration, not this file, is what creates the tables; the test
``test_models_match_migrations`` fails if the two drift apart.
"""

from datetime import date, datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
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
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship

from beacon.db import Base
from beacon.domain.actions import (
    HARD_FLOOR,
    MESSAGE_ROLES,
    MESSAGE_STATES,
    ActionName,
    Policy,
    ProposalStatus,
)
from beacon.domain.agents import PLATFORMS, AgentActionKind, AgentActionState
from beacon.domain.audience import AUDIENCES, Audience
from beacon.domain.directives import DirectiveKind
from beacon.domain.reviews import (
    CommentAuthor,
    CommentSide,
    CommentState,
    PrState,
    ReviewEvent,
    ReviewState,
    RunStatus,
)
from beacon.domain.status import (
    MAX_STALE_AFTER_SECONDS,
    MIN_STALE_AFTER_SECONDS,
    TURN_KINDS,
    SessionStatus,
    TurnKind,
)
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


def _in(values: list[str]) -> str:
    return "(" + ", ".join(f"'{value}'" for value in values) + ")"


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
    # The newest *turn*: a prompt (UserPromptSubmit) or a final answer (Stop)
    # with a message. Tool events change last_message but never these three,
    # so the monitor can show what the session is doing, not its last Bash call.
    last_turn_kind: Mapped[TurnKind | None] = mapped_column(Text)
    last_turn_message: Mapped[str | None] = mapped_column(Text)
    # The turn event's own (reporter) timestamp, clamped like last_event_at
    # (MAX_CLOCK_SKEW): orders late retries.
    last_turn_at: Mapped[datetime | None] = mapped_column(Timestamp)
    first_seen_at: Mapped[datetime] = mapped_column(Timestamp)
    # The reporter's clock: orders events from one machine.
    last_event_at: Mapped[datetime] = mapped_column(Timestamp)
    # Beacon's clock: drives staleness, immune to a machine's clock skew.
    last_event_received_at: Mapped[datetime] = mapped_column(Timestamp)
    # Set by "acknowledge"; silences the alert until the next event.
    acked_at: Mapped[datetime | None] = mapped_column(Timestamp)
    # Resolved from the git remote through project_repos. Ingest creates a
    # session only when this is set; it is None afterwards only if the repo
    # was removed from the project or the project deleted (the session stays).
    project_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("projects.project_id", ondelete="SET NULL")
    )
    # Normalised form only (github.com/owner/repo). The raw URL can carry a
    # token, so it is never stored.
    git_remote: Mapped[str | None] = mapped_column(Text)
    git_branch: Mapped[str | None] = mapped_column(Text)
    git_head: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint(
            f"last_turn_kind IS NULL OR last_turn_kind IN {_in(list(TURN_KINDS))}",
            name="last_turn_kind",
        ),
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
    # Which ledger entries this machine's sessions may read (domain/audience.py).
    # Set by the operator at enrollment, never by the machine.
    audience: Mapped[Audience] = mapped_column(Text, server_default=text("'cloud'"))
    # The machine agent may act on this machine (PLAN-009). Off until a
    # human turns it on in the panel: an enrolled machine only reports.
    # Independent of `audience`: one decides what the machine's sessions may
    # read, this one whether Beacon may act on the machine at all.
    agent_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))

    __table_args__ = (
        CheckConstraint(f"audience IN {_in(list(AUDIENCES))}", name="audience"),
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
    # The audience the machine this invitation creates will have.
    audience: Mapped[Audience] = mapped_column(Text, server_default=text("'cloud'"))

    __table_args__ = (CheckConstraint(f"audience IN {_in(list(AUDIENCES))}", name="audience"),)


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
    # How long this project's sessions may stay quiet before they count as
    # stale (and their task leases run out). NULL: the server default,
    # BEACON_STALE_AFTER_SECONDS.
    stale_after_seconds: Mapped[int | None] = mapped_column(Integer)
    # What the review model is told to check a pull request against (it sees
    # nothing else of the task). NULL: Beacon's built-in guidelines.
    review_guidelines: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint("slug ~ '^[a-z0-9][a-z0-9-]{0,62}$'", name="slug_format"),
        CheckConstraint(
            f"stale_after_seconds BETWEEN {MIN_STALE_AFTER_SECONDS} AND {MAX_STALE_AFTER_SECONDS}",
            name="stale_after_range",
        ),
        # Two projects never share a KB space. Partial: any number of
        # projects may have no kb_path (NULL), which a plain unique
        # constraint would allow too, but this states the intent.
        Index(
            "projects_kb_path_uq",
            "kb_path",
            unique=True,
            postgresql_where=text("kb_path IS NOT NULL"),
        ),
    )


class ProjectRepo(Base):
    """One repository (normalised remote URL) mapped to the project it belongs to."""

    __tablename__ = "project_repos"

    # The primary key, so a repository belongs to at most one project.
    remote_url_normalized: Mapped[str] = mapped_column(Text, primary_key=True)
    project_id: Mapped[str] = mapped_column(
        Text, ForeignKey("projects.project_id", ondelete="CASCADE"), index=True
    )
    added_at: Mapped[datetime] = mapped_column(Timestamp)


class SeenRemote(Base):
    """A repository (normalised remote URL) that sent events while no project
    owned it: what the panel lists as "unassigned".

    Beacon keeps only the sessions that belong to a project, so this is all it
    remembers of the rest: enough to offer the repository to a project, not a
    session, an event or a message. Rows stay when a project takes the repo
    over (the listing hides owned repos), so a repo that is removed again shows
    up with its history.
    """

    __tablename__ = "seen_remotes"

    remote_url_normalized: Mapped[str] = mapped_column(Text, primary_key=True)
    first_seen_at: Mapped[datetime] = mapped_column(Timestamp)
    # Beacon's clock, like sessions.last_event_received_at.
    last_seen_at: Mapped[datetime] = mapped_column(Timestamp)
    # Events received, not distinct ones: a retried POST of an event that was
    # never stored cannot be told apart from a new one.
    event_count: Mapped[int] = mapped_column(BigInteger)
    # Where the newest event was checked out, as an example for the panel.
    example_cwd: Mapped[str | None] = mapped_column(Text)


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
        # refused: the KB link declined a write (a conflict or a secret).
        CheckConstraint("outcome IN ('ok', 'denied', 'error', 'refused')", name="outcome"),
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
    # The code-review flow (docs/github.md), for a task of a project with a
    # repository: the repository (a normalised remote, one of the project's),
    # the branch the work starts from, and the branch Beacon names for it
    # (beacon/<task_id>). All three or none.
    repo: Mapped[str | None] = mapped_column(Text)
    base_branch: Mapped[str | None] = mapped_column(Text)
    work_branch: Mapped[str | None] = mapped_column(Text)
    # The pull request of work_branch, as the GitHub App last saw it.
    pr_number: Mapped[int | None] = mapped_column(Integer)
    pr_url: Mapped[str | None] = mapped_column(Text)
    pr_state: Mapped[str | None] = mapped_column(Text)
    pr_head_sha: Mapped[str | None] = mapped_column(Text)
    pr_checked_at: Mapped[datetime | None] = mapped_column(Timestamp)

    __table_args__ = (
        # The board's order: best work first, then FIFO.
        Index("ix_tasks_board", "status", text("priority DESC"), "created_at"),
        # A project's tasks: the project page and its Knowledge tab's counts.
        Index("ix_tasks_project_id", "project_id"),
        # The pull-request sync's scan: tasks with a branch, least recently checked first.
        Index(
            "ix_tasks_pr_sync",
            "pr_checked_at",
            postgresql_where=text("work_branch IS NOT NULL"),
        ),
        CheckConstraint("max_attempts >= 1", name="max_attempts_positive"),
        CheckConstraint("attempts >= 0", name="attempts_not_negative"),
        CheckConstraint(f"created_by_kind IN {ACTOR_KINDS_SQL}", name="created_by_kind"),
        CheckConstraint(
            "(repo IS NULL AND base_branch IS NULL AND work_branch IS NULL)"
            " OR (repo IS NOT NULL AND base_branch IS NOT NULL AND work_branch IS NOT NULL)",
            name="branch_fields_together",
        ),
        CheckConstraint(
            f"pr_state IS NULL OR pr_state IN {_in([s.value for s in PrState])}",
            name="pr_state",
        ),
    )


class Assignment(Base):
    """One attempt: a task leased to one session. ``released_at IS NULL``
    is what "live" means.

    There is no stored lease expiry: it is computed as
    ``greatest(claimed_at, session.last_event_received_at) + stale_after``
    (the session's project's threshold, else the server default), so a
    session that keeps reporting keeps its lease.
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
        # A session's replies, newest first (the panel's list of them).
        Index("ix_directives_session_id_created_at", "session_id", "created_at"),
        CheckConstraint(f"kind IN {_in([k.value for k in DirectiveKind])}", name="kind"),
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


# --- the agent ledger ----------------------------------------------------------
#
# The log tables are partitioned: `ledger` and `ledger_current` by project
# (LIST), `ephemeral` by day (RANGE). Only the parents are models; their
# partitions are created at runtime by beacon/ledger/partitions.py and are
# invisible here (beacon/partitions.py tells Alembic to ignore them).

LEDGER_TYPES = [
    "finding",
    "decision",
    "convention",
    "question",
    "answer",
    "status",
    "handoff",
    "checkpoint",
    "retraction",
]
LEDGER_STATUSES = ["proposed", "accepted", "rejected", "superseded"]
LEDGER_VISIBILITIES = ["shared", "lan-only", "private"]
LEDGER_TRUSTS = ["human", "reviewed", "agent", "system", "kb"]
LEDGER_CONFIDENCES = ["low", "medium", "high"]

# Postgres computes this column on every insert: the words of the summary
# and of every text part of the body. 'simple' = no language-specific
# stemming, because entries mix English, Polish and code.
LEDGER_SEARCH_SQL = (
    "to_tsvector('simple'::regconfig, summary || ' ' || "
    "coalesce(jsonb_path_query_array(body, '$[*].text')::text, ''))"
)


def _entry_checks() -> tuple[CheckConstraint, ...]:
    """The CHECKs `ledger` and `ephemeral` share. The naming convention adds
    the table name, so each table gets its own ck_<table>_<name>."""
    return (
        CheckConstraint(f"type IN {_in(LEDGER_TYPES)}", name="type"),
        CheckConstraint(f"status IS NULL OR status IN {_in(LEDGER_STATUSES)}", name="status"),
        # Decisions and conventions carry a subject and a status; nothing
        # else has a status.
        CheckConstraint(
            "CASE WHEN type IN ('decision', 'convention') "
            "THEN status IS NOT NULL AND subject IS NOT NULL ELSE status IS NULL END",
            name="status_for_decisions",
        ),
        CheckConstraint(
            "char_length(summary) BETWEEN 1 AND 200 AND summary !~ '[\\r\\n]'", name="summary"
        ),
        CheckConstraint(f"visibility IN {_in(LEDGER_VISIBILITIES)}", name="visibility"),
        CheckConstraint(f"trust IN {_in(LEDGER_TRUSTS)}", name="trust"),
        CheckConstraint(
            f"confidence IS NULL OR confidence IN {_in(LEDGER_CONFIDENCES)}", name="confidence"
        ),
        CheckConstraint(f"actor_kind IN {ACTOR_KINDS_SQL}", name="actor_kind"),
    )


class LedgerCounter(Base):
    """The next ``seq`` of one project's ledger, and its partition number.

    A row of its own rather than a column on ``projects``, so the row lock
    every append takes never blocks an edit of the project. Taking that lock
    first is what makes ``seq`` gap-free and commit-ordered. The row exists
    exactly when the project's partitions do.
    """

    __tablename__ = "ledger_counters"

    project_id: Mapped[str] = mapped_column(
        Text, ForeignKey("projects.project_id", ondelete="RESTRICT"), primary_key=True
    )
    next_seq: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    # Used in partition names (ledger_p_<n>), so DDL never puts text a user
    # chose into an identifier.
    partition_no: Mapped[int] = mapped_column(Integer, Identity(), unique=True)

    __table_args__ = (CheckConstraint("next_seq >= 1", name="next_seq_positive"),)


class _EntryColumns:
    """The columns of one ledger entry, shared by ``ledger`` and ``ephemeral``.

    A *mixin*: a plain class whose ``mapped_column`` attributes SQLAlchemy
    copies into each model that inherits from it, so the two tables cannot
    drift apart column by column.
    """

    # Envelope (client content, validated by beacon/ledger/schema.py).
    project_id: Mapped[str] = mapped_column(Text, primary_key=True)
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    # ULID chosen by the client: what makes a retried append harmless.
    id: Mapped[str] = mapped_column(Text)
    type: Mapped[str] = mapped_column(Text)
    subject: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str | None] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text)
    body: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    # Relations to other entries, by id.
    refs: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'::text[]"))
    supersedes: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'::text[]"))
    answers: Mapped[str | None] = mapped_column(Text)
    derived_from: Mapped[list[str]] = mapped_column(
        ARRAY(Text), server_default=text("'{}'::text[]")
    )
    covers_until_seq: Mapped[int | None] = mapped_column(BigInteger)
    # Epistemics.
    confidence: Mapped[str | None] = mapped_column(Text)
    valid_from: Mapped[datetime | None] = mapped_column(Timestamp)
    valid_until: Mapped[datetime | None] = mapped_column(Timestamp)
    git_repo: Mapped[str | None] = mapped_column(Text)
    git_branch: Mapped[str | None] = mapped_column(Text)
    git_commit: Mapped[str | None] = mapped_column(Text)
    # Stamped by the server from the principal; never taken from the client
    # (visibility is the client's choice, checked against a closed list).
    visibility: Mapped[str] = mapped_column(Text)
    trust: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text)
    actor_kind: Mapped[str] = mapped_column(Text)
    machine_id: Mapped[str | None] = mapped_column(Text)
    machine: Mapped[str | None] = mapped_column(Text)
    session_id: Mapped[str | None] = mapped_column(Text)
    # The session's tool (claude-code, codex, local-llm, ...).
    agent: Mapped[str | None] = mapped_column(Text)
    # Whatever the client said its model was; rendered as "client-reported".
    model: Mapped[str | None] = mapped_column(Text)
    recorded_at: Mapped[datetime] = mapped_column(Timestamp)


class LedgerEntry(_EntryColumns, Base):
    """One entry of a project's permanent log. Append-only (a trigger in the
    migration rejects UPDATE and DELETE).

    There is no foreign key to ``sessions``: provenance must outlive any
    cleanup of old sessions.
    """

    __tablename__ = "ledger"

    # RESTRICT: a project row cannot vanish under its partitions; deleting a
    # project drops them first (beacon/ledger/partitions.py).
    project_id: Mapped[str] = mapped_column(
        Text, ForeignKey("projects.project_id", ondelete="RESTRICT"), primary_key=True
    )
    search: Mapped[str] = mapped_column(TSVECTOR, Computed(LEDGER_SEARCH_SQL, persisted=True))

    __table_args__ = (
        UniqueConstraint("project_id", "id", name="uq_ledger_project_id"),
        Index(
            "ix_ledger_subject",
            "project_id",
            "subject",
            text("seq DESC"),
            postgresql_where=text("subject IS NOT NULL"),
        ),
        Index(
            "ix_ledger_questions", "project_id", "seq", postgresql_where=text("type = 'question'")
        ),
        Index(
            "ix_ledger_answers",
            "project_id",
            "answers",
            postgresql_where=text("answers IS NOT NULL"),
        ),
        Index("ix_ledger_session", "project_id", "session_id", "seq"),
        Index("ix_ledger_search", "search", postgresql_using="gin"),
        *_entry_checks(),
        {"postgresql_partition_by": "LIST (project_id)"},
    )


class EphemeralEntry(_EntryColumns, Base):
    """A short-lived entry (``status``), visible for ``BEACON_LEDGER_STATUS_TTL_DAYS``.

    Partitioned by day: expiry is ``DROP TABLE`` of a whole day, which frees
    the space at once, instead of a DELETE that leaves the table file full.
    Same counter as ``ledger``, so one cursor covers both. Append-only too.
    """

    __tablename__ = "ephemeral"

    recorded_at: Mapped[datetime] = mapped_column(Timestamp, primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(Timestamp)

    __table_args__ = (
        Index("ix_ephemeral_id", "project_id", "id"),
        Index("ix_ephemeral_recent", "project_id", text("recorded_at DESC")),
        Index("ix_ephemeral_session", "project_id", "session_id", "seq"),
        *_entry_checks(),
        {"postgresql_partition_by": "RANGE (recorded_at)"},
    )


class LedgerCurrent(Base):
    """The compacted view: per subject, the latest entry, the accepted one
    and the pending proposal. Upserted in the append transaction (Kafka's
    compacted topic, kept as a table so reading it is one index lookup)."""

    __tablename__ = "ledger_current"

    project_id: Mapped[str] = mapped_column(Text, primary_key=True)
    subject: Mapped[str] = mapped_column(Text, primary_key=True)
    latest_seq: Mapped[int] = mapped_column(BigInteger)
    latest_type: Mapped[str] = mapped_column(Text)
    # Set only by a human acceptance.
    accepted_seq: Mapped[int | None] = mapped_column(BigInteger)
    accepted_entry_id: Mapped[str | None] = mapped_column(Text)
    # An agent's proposal waiting in the review queue.
    pending_seq: Mapped[int | None] = mapped_column(BigInteger)
    # Where the accepted decision lives in the knowledge base (the KB link).
    kb_ref: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(Timestamp)

    __table_args__ = (
        Index(
            "ix_ledger_current_pending",
            "project_id",
            postgresql_where=text("pending_seq IS NOT NULL"),
        ),
        {"postgresql_partition_by": "LIST (project_id)"},
    )


class LedgerCursor(Base):
    """How far one reader has read a project's ledger.

    ``consumer_id`` is ``session:<id>`` or ``participant:<machine>/<tool>``
    (a machine-and-tool pair remembers its place across sessions).
    """

    __tablename__ = "ledger_cursors"

    project_id: Mapped[str] = mapped_column(
        Text, ForeignKey("projects.project_id", ondelete="CASCADE"), primary_key=True
    )
    consumer_id: Mapped[str] = mapped_column(Text, primary_key=True)
    last_seq: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    # When this session got its one "log what you found" nudge on Stop.
    nudged_at: Mapped[datetime | None] = mapped_column(Timestamp)
    updated_at: Mapped[datetime] = mapped_column(Timestamp)


class LedgerRetracted(Base):
    """Entries a retraction withdrew. Mutable state beside the append-only
    log: the retraction itself is a ledger entry; this row makes "is it
    retracted?" one index lookup."""

    __tablename__ = "ledger_retracted"

    project_id: Mapped[str] = mapped_column(
        Text, ForeignKey("projects.project_id", ondelete="CASCADE"), primary_key=True
    )
    entry_id: Mapped[str] = mapped_column(Text, primary_key=True)
    retraction_seq: Mapped[int] = mapped_column(BigInteger)
    by_actor_kind: Mapped[str] = mapped_column(Text)

    __table_args__ = (CheckConstraint(f"by_actor_kind IN {ACTOR_KINDS_SQL}", name="by_actor_kind"),)


class LedgerQuarantine(Base):
    """A source whose entries are hidden from every agent-facing read.

    The entries stay stored (the panel shows them with a badge); lifting the
    quarantine shows them again. ``project_id`` None means every project.
    """

    __tablename__ = "ledger_quarantine"

    quarantine_id: Mapped[str] = mapped_column(Text, primary_key=True)
    project_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("projects.project_id", ondelete="CASCADE")
    )
    # "machine" (source_id = machine_id) or "session" (source_id = session_id).
    source_kind: Mapped[str] = mapped_column(Text)
    source_id: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(Timestamp)
    lifted_at: Mapped[datetime | None] = mapped_column(Timestamp)

    __table_args__ = (
        # One live quarantine per source and scope. NULLS NOT DISTINCT: two
        # "all projects" rows (project_id NULL) count as duplicates too.
        Index(
            "uq_ledger_quarantine_live",
            "project_id",
            "source_kind",
            "source_id",
            unique=True,
            postgresql_where=text("lifted_at IS NULL"),
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint("source_kind IN ('machine', 'session')", name="source_kind"),
    )


# --- the knowledge-base link (PLAN-007) ---------------------------------------------

KB_PAGE_KINDS = ["adr", "canonical", "other"]
KB_WRITE_KINDS = ["digest", "daily_log"]
KB_WRITE_STATES = ["ok", "conflict", "detached", "frozen", "error"]
KB_ADR_STATES = ["pending", "created", "failed"]


class KbPage(Base):
    """One page of the knowledge base, as the poller last saw it.

    Pages under a linked project's ``kb_path`` are read and carry a title,
    front matter and status; every other page is listing metadata only.
    """

    __tablename__ = "kb_pages"

    # The page name without ".md".
    path: Mapped[str] = mapped_column(Text, primary_key=True)
    project_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("projects.project_id", ondelete="SET NULL")
    )
    title: Mapped[str | None] = mapped_column(Text)
    # YAML front matter made JSON-safe (dates become ISO strings).
    front_matter: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    kind: Mapped[str] = mapped_column(Text, server_default=text("'other'"))
    adr_number: Mapped[int | None] = mapped_column(Integer)
    # Lower-case: accepted, superseded, rejected, proposed...
    status: Mapped[str | None] = mapped_column(Text)
    # The KB's lastModified (milliseconds). Compared for equality only.
    last_modified: Mapped[int] = mapped_column(BigInteger)
    size: Mapped[int] = mapped_column(Integer)
    # NULL: the body was never read (the page is not in a linked project).
    content_sha256: Mapped[str | None] = mapped_column(Text)
    seen_at: Mapped[datetime] = mapped_column(Timestamp)
    # The text of a page its owner marked ``visibility: shared``, which may go
    # to a hosted model, cut to what ``kb/share.py`` allows. NULL for every
    # other page: the rest of the KB's text is never kept.
    shared_body: Mapped[str | None] = mapped_column(Text)
    # When ``shared_body`` last changed (set, edited, cleared): the cursor
    # ``embed_enqueue`` scans by. NULL until the page was ever shared.
    share_updated_at: Mapped[datetime | None] = mapped_column(Timestamp)
    deleted_at: Mapped[datetime | None] = mapped_column(Timestamp)

    __table_args__ = (
        Index("ix_kb_pages_project_kind", "project_id", "kind"),
        Index("ix_kb_pages_project_adr", "project_id", "adr_number"),
        Index(
            "ix_kb_pages_share_updated",
            "share_updated_at",
            postgresql_where=text("share_updated_at IS NOT NULL"),
        ),
        CheckConstraint(f"kind IN {_in(KB_PAGE_KINDS)}", name="kind"),
    )


class KbWrite(Base):
    """A page Beacon owns in the KB (``<kb_path>/80-Agents/...``) and the
    baseline its write guard compares against."""

    __tablename__ = "kb_writes"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    path: Mapped[str] = mapped_column(Text, unique=True)
    project_id: Mapped[str] = mapped_column(
        Text, ForeignKey("projects.project_id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(Text)
    # The day a daily log page covers.
    day: Mapped[date | None] = mapped_column(Date)
    # X-Last-Modified read back after Beacon's last write. NULL: Beacon
    # expects no page there (it never wrote one, or it was resolved so).
    recorded_last_modified: Mapped[int | None] = mapped_column(BigInteger)
    content_sha256: Mapped[str | None] = mapped_column(Text)
    # SHA-256 of the text Beacon is sending to the KB, committed before the
    # request. Set means the write is unconfirmed: the page may already hold
    # these bytes although no baseline was recorded. Cleared with the baseline.
    attempt_sha256: Mapped[str | None] = mapped_column(Text)
    written_at: Mapped[datetime | None] = mapped_column(Timestamp)
    state: Mapped[str] = mapped_column(Text, server_default=text("'ok'"))
    conflict_at: Mapped[datetime | None] = mapped_column(Timestamp)
    last_error: Mapped[str | None] = mapped_column(Text)
    # Entries left out of the last render because they looked like secrets.
    withheld_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))

    __table_args__ = (
        CheckConstraint(f"kind IN {_in(KB_WRITE_KINDS)}", name="kind"),
        CheckConstraint(f"state IN {_in(KB_WRITE_STATES)}", name="state"),
    )


class KbAdrRequest(Base):
    """An ADR page to create for an accepted decision. Unique per decision,
    which makes acceptance idempotent; Beacon never edits the page after."""

    __tablename__ = "kb_adr_requests"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    project_id: Mapped[str] = mapped_column(
        Text, ForeignKey("projects.project_id", ondelete="CASCADE")
    )
    # The accepted entry (the human's copy of the proposal).
    ledger_seq: Mapped[int] = mapped_column(BigInteger)
    entry_id: Mapped[str] = mapped_column(Text)
    subject: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text, server_default=text("'pending'"))
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    adr_number: Mapped[int | None] = mapped_column(Integer)
    kb_ref: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(Timestamp)
    done_at: Mapped[datetime | None] = mapped_column(Timestamp)

    __table_args__ = (
        UniqueConstraint("project_id", "ledger_seq"),
        CheckConstraint(f"state IN {_in(KB_ADR_STATES)}", name="state"),
    )


class KbSyncState(Base):
    """How the last KB poll went: one row, overwritten."""

    __tablename__ = "kb_sync_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    last_poll_at: Mapped[datetime | None] = mapped_column(Timestamp)
    last_ok_at: Mapped[datetime | None] = mapped_column(Timestamp)
    last_error: Mapped[str | None] = mapped_column(Text)
    pages_total: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    pages_indexed: Mapped[int] = mapped_column(Integer, server_default=text("0"))

    __table_args__ = (CheckConstraint("id = 1", name="single_row"),)


# --- the AI chat: conversations, messages, proposals, action policies ----------

ACTION_NAMES = [a.value for a in ActionName]
FLOOR_NAMES = sorted(a.value for a in HARD_FLOOR)


class Conversation(Base):
    """One chat thread with the orchestrator model."""

    __tablename__ = "conversations"

    conversation_id: Mapped[str] = mapped_column(Text, primary_key=True)
    title: Mapped[str] = mapped_column(Text)
    # The per-conversation model switch (ADR-033); None means the default.
    model: Mapped[str | None] = mapped_column(Text)
    # Older messages compacted by the fast model; it covers seq <= summary_upto_seq.
    summary: Mapped[str | None] = mapped_column(Text)
    summary_upto_seq: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(Timestamp)
    updated_at: Mapped[datetime] = mapped_column(Timestamp)
    archived_at: Mapped[datetime | None] = mapped_column(Timestamp)

    # A relationship is a Python-side link, not a column: ``conversation
    # .messages`` is the list of its ChatMessage rows, in seq order.
    # lazy="raise": async SQLAlchemy cannot load it implicitly, so reading it
    # without asking for it up front (selectinload) is an error, not a
    # hidden query. passive_deletes: the database's ON DELETE CASCADE
    # removes the messages; SQLAlchemy need not load them first.
    messages: Mapped[list["ChatMessage"]] = relationship(
        back_populates="conversation",
        order_by="ChatMessage.seq",
        lazy="raise",
        passive_deletes=True,
    )

    __table_args__ = (Index("ix_conversations_updated_at", "updated_at"),)


class ChatMessage(Base):
    """One message of a conversation: the human's, the model's, a tool's
    result, or the outcome of a proposal (``action_result``)."""

    __tablename__ = "messages"

    message_id: Mapped[str] = mapped_column(Text, primary_key=True)
    conversation_id: Mapped[str] = mapped_column(
        Text, ForeignKey("conversations.conversation_id", ondelete="CASCADE")
    )
    seq: Mapped[int] = mapped_column(Integer)
    role: Mapped[str] = mapped_column(Text)
    content: Mapped[str | None] = mapped_column(Text)
    # An assistant message's tool calls, as the OpenAI API shapes them.
    tool_calls: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    # A tool message answers this call of this tool.
    tool_call_id: Mapped[str | None] = mapped_column(Text)
    tool_name: Mapped[str | None] = mapped_column(Text)
    # The model that wrote an assistant message (the panel labels each one).
    model: Mapped[str | None] = mapped_column(Text)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    # The content carries fenced session text (a session's own words).
    untrusted: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # An assistant message is written as "interrupted" when it starts and
    # becomes "complete" when it ends, so a crash mid-stream leaves it marked.
    state: Mapped[str] = mapped_column(Text, server_default=text("'complete'"))
    created_at: Mapped[datetime] = mapped_column(Timestamp)

    conversation: Mapped[Conversation] = relationship(back_populates="messages", lazy="raise")

    __table_args__ = (
        UniqueConstraint("conversation_id", "seq"),
        CheckConstraint(f"role IN {_in(list(MESSAGE_ROLES))}", name="role"),
        CheckConstraint(f"state IN {_in(list(MESSAGE_STATES))}", name="state"),
    )


class Proposal(Base):
    """A write the model asked for (ADR-034): it runs only under its policy,
    or after a human's click, and every step is audited."""

    __tablename__ = "proposals"

    proposal_id: Mapped[str] = mapped_column(Text, primary_key=True)
    conversation_id: Mapped[str] = mapped_column(
        Text, ForeignKey("conversations.conversation_id", ondelete="CASCADE")
    )
    # The assistant message whose tool call asked for it.
    message_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("messages.message_id", ondelete="CASCADE")
    )
    tool_call_id: Mapped[str | None] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    # Validated by the action's payload model before the row exists.
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    payload_digest: Mapped[str] = mapped_column(Text)
    # The policy in force when it was proposed (after the floor and the
    # read-untrusted rule), shown on the card.
    policy: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    # The turn that proposed it had read session text (fenced data).
    read_untrusted: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    decided_by_kind: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(Timestamp)
    executed_at: Mapped[datetime | None] = mapped_column(Timestamp)
    expires_at: Mapped[datetime] = mapped_column(Timestamp)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(Timestamp)

    __table_args__ = (
        Index(
            "ix_proposals_pending",
            "status",
            postgresql_where=text("status = 'pending'"),
        ),
        Index("ix_proposals_conversation", "conversation_id", "created_at"),
        CheckConstraint(f"action IN {_in(ACTION_NAMES)}", name="action"),
        CheckConstraint(f"policy IN {_in([p.value for p in Policy])}", name="policy"),
        CheckConstraint(f"status IN {_in([s.value for s in ProposalStatus])}", name="status"),
        CheckConstraint(f"decided_by_kind IN {ACTOR_KINDS_SQL}", name="decided_by_kind"),
    )


class ActionPolicy(Base):
    """The policy of one action. No rows are seeded: a missing row means
    ``confirm`` (ADR-037)."""

    __tablename__ = "action_policies"

    action: Mapped[str] = mapped_column(Text, primary_key=True)
    policy: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(Timestamp)
    updated_by: Mapped[str] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint(f"action IN {_in(ACTION_NAMES)}", name="action"),
        CheckConstraint(f"policy IN {_in([p.value for p in Policy])}", name="policy"),
        # The database's copy of ADR-037's hard floor, behind the API's and
        # the code's: even a row written by hand cannot make these `auto`.
        CheckConstraint(
            f"NOT (action IN {_in(FLOOR_NAMES)} AND policy = 'auto')", name="hard_floor"
        ),
    )


# The embedder's output size. Fixed: changing it means a migration and
# re-embedding everything (README: "Embeddings").
EMBED_DIMENSIONS = 1024
EMBED_SOURCE_KINDS = ["transcript_window", "task_result", "chat_summary", "ledger_entry", "kb_page"]
EMBED_TSV_SQL = "to_tsvector('simple'::regconfig, content)"


class Embedding(Base):
    """One chunk of past work, for ``search_history``: its text, its
    full-text vector (computed by Postgres) and, once the worker got to it,
    its embedding. ``embedding IS NULL`` is the backlog."""

    __tablename__ = "embeddings"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    source_kind: Mapped[str] = mapped_column(Text)
    # The event, task, conversation or ledger entry it was cut from.
    source_id: Mapped[str] = mapped_column(Text)
    chunk_no: Mapped[int] = mapped_column(Integer)
    project_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("projects.project_id", ondelete="SET NULL")
    )
    session_id: Mapped[str | None] = mapped_column(Text)
    # A ledger entry's visibility (re-checked at search time); NULL otherwise.
    visibility: Mapped[str | None] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    content_sha256: Mapped[str] = mapped_column(Text)
    content_tsv: Mapped[str | None] = mapped_column(
        TSVECTOR, Computed(EMBED_TSV_SQL, persisted=True)
    )
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBED_DIMENSIONS))
    embed_model: Mapped[str | None] = mapped_column(Text)
    # When the source happened (the event, the task's last change, ...).
    source_at: Mapped[datetime] = mapped_column(Timestamp)
    created_at: Mapped[datetime] = mapped_column(Timestamp)
    embedded_at: Mapped[datetime | None] = mapped_column(Timestamp)

    __table_args__ = (
        # The same text of the same kind is embedded once: overlapping
        # transcript windows sent by successive events collapse here.
        UniqueConstraint("source_kind", "content_sha256", name="uq_embeddings_source_kind"),
        CheckConstraint(f"source_kind IN {_in(EMBED_SOURCE_KINDS)}", name="source_kind"),
        Index(
            "ix_embeddings_vector",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_embeddings_tsv", "content_tsv", postgresql_using="gin"),
        Index("ix_embeddings_backlog", "id", postgresql_where=text("embedding IS NULL")),
        Index("ix_embeddings_source", "source_kind", "source_id"),
        # The panel's per-project counts and chunk list (migration 0023).
        Index("ix_embeddings_project_kind", "project_id", "source_kind"),
    )


class EmbedCursor(Base):
    """How far ``embed_enqueue`` has scanned one source."""

    __tablename__ = "embed_cursors"

    source_kind: Mapped[str] = mapped_column(Text, primary_key=True)
    last_seen_at: Mapped[datetime] = mapped_column(Timestamp)
    updated_at: Mapped[datetime] = mapped_column(Timestamp)

    __table_args__ = (
        CheckConstraint(f"source_kind IN {_in(EMBED_SOURCE_KINDS)}", name="source_kind"),
    )


# --- the machine agent (PLAN-009) ---------------------------------------------------


class AgentConnection(Base):
    """A machine's agent connection: the current one, or the last one.

    One row per machine, overwritten on every connect. Presence is
    ``disconnected_at IS NULL`` and a recent heartbeat
    (``beacon/agents/presence.py``).
    """

    __tablename__ = "agent_connections"

    machine_id: Mapped[str] = mapped_column(
        Text, ForeignKey("machines.machine_id", ondelete="CASCADE"), primary_key=True
    )
    conn_id: Mapped[str] = mapped_column(Text)
    connected_at: Mapped[datetime] = mapped_column(Timestamp)
    disconnected_at: Mapped[datetime | None] = mapped_column(Timestamp)
    # The WebSocket close code, when Beacon knows it (4401 revoked, ...).
    close_code: Mapped[int | None] = mapped_column(Integer)
    last_heartbeat_at: Mapped[datetime] = mapped_column(Timestamp)
    agent_version: Mapped[str] = mapped_column(Text)
    protocol_version: Mapped[int] = mapped_column(Integer)
    platform: Mapped[str] = mapped_column(Text)
    capabilities: Mapped[dict[str, Any]] = mapped_column(JSONB)
    managed_sessions: Mapped[int] = mapped_column(Integer, server_default=text("0"))

    __table_args__ = (CheckConstraint(f"platform IN {_in(list(PLATFORMS))}", name="platform"),)


AGENT_ACTION_KINDS = [kind.value for kind in AgentActionKind]
AGENT_ACTION_STATES = [state.value for state in AgentActionState]


class AgentAction(Base):
    """One action sent (or to be sent) to a machine's agent.

    ``action_id`` (a UUID made by Beacon) is the only correlation key and the
    idempotency key: an agent that sees the same id twice answers with the
    stored result instead of running it again.
    """

    __tablename__ = "agent_actions"

    action_id: Mapped[str] = mapped_column(Text, primary_key=True)
    machine_id: Mapped[str] = mapped_column(
        Text, ForeignKey("machines.machine_id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(Text)
    params: Mapped[dict[str, Any]] = mapped_column(JSONB)
    params_digest: Mapped[str] = mapped_column(Text)
    # The session it starts, feeds or stops (start_session: the id the agent
    # chose, copied from its result). "Started by Beacon" is a join on it.
    session_id: Mapped[str | None] = mapped_column(Text)
    proposal_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("proposals.proposal_id", ondelete="SET NULL")
    )
    actor_kind: Mapped[str] = mapped_column(Text)
    actor_id: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(Timestamp)
    sent_at: Mapped[datetime | None] = mapped_column(Timestamp)
    finished_at: Mapped[datetime | None] = mapped_column(Timestamp)
    expires_at: Mapped[datetime] = mapped_column(Timestamp)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error_code: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("ix_agent_actions_machine_state", "machine_id", "state"),
        Index("ix_agent_actions_machine_created", "machine_id", "created_at"),
        Index("ix_agent_actions_session_id", "session_id"),
        CheckConstraint(f"kind IN {_in(AGENT_ACTION_KINDS)}", name="kind"),
        CheckConstraint(f"state IN {_in(AGENT_ACTION_STATES)}", name="state"),
        CheckConstraint(f"actor_kind IN {ACTOR_KINDS_SQL}", name="actor_kind"),
    )


# --- code review of a task's pull request (docs/github.md) ----------------------------


class ReviewRun(Base):
    """One review model's pass over a task's pull request. It only drafts
    comments; the operator decides what reaches GitHub."""

    __tablename__ = "review_runs"

    run_id: Mapped[str] = mapped_column(Text, primary_key=True)
    task_id: Mapped[str] = mapped_column(Text, ForeignKey("tasks.task_id", ondelete="CASCADE"))
    pr_number: Mapped[int] = mapped_column(Integer)
    # The head commit the model read: its drafts anchor to this commit.
    commit_sha: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    # The model's overall verdict, as data (never markup).
    summary: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    comment_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    # Progress: the run reviews one changed file per job, then the whole pull
    # request once. units_total is set when the run knows its files.
    units_total: Mapped[int | None] = mapped_column(Integer)
    units_done: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    # Comments dropped because their quotes were not in the code, and drafts
    # the last step discarded as repeats: shown as numbers on the review page.
    unverified_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    repeat_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(Timestamp)
    started_at: Mapped[datetime | None] = mapped_column(Timestamp)
    finished_at: Mapped[datetime | None] = mapped_column(Timestamp)

    __table_args__ = (
        Index("ix_review_runs_task_created", "task_id", "created_at"),
        CheckConstraint(f"status IN {_in([s.value for s in RunStatus])}", name="status"),
    )


class CodeReview(Base):
    """A review the operator submitted to GitHub through the App (or tried to)."""

    __tablename__ = "code_reviews"

    review_id: Mapped[str] = mapped_column(Text, primary_key=True)
    task_id: Mapped[str] = mapped_column(Text, ForeignKey("tasks.task_id", ondelete="CASCADE"))
    pr_number: Mapped[int] = mapped_column(Integer)
    commit_sha: Mapped[str] = mapped_column(Text)
    event: Mapped[str] = mapped_column(Text)
    body: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text)
    # What GitHub answered: its review id and page, or why it refused.
    github_review_id: Mapped[int | None] = mapped_column(BigInteger)
    github_url: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    actor_kind: Mapped[str] = mapped_column(Text)
    actor_id: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(Timestamp)
    submitted_at: Mapped[datetime | None] = mapped_column(Timestamp)

    __table_args__ = (
        Index("ix_code_reviews_task_created", "task_id", "created_at"),
        # One submit in flight per task: a second one fails on this index.
        Index(
            "uq_code_reviews_one_pending",
            "task_id",
            unique=True,
            postgresql_where=text("state = 'pending'"),
        ),
        CheckConstraint(f"event IN {_in([e.value for e in ReviewEvent])}", name="event"),
        CheckConstraint(f"state IN {_in([s.value for s in ReviewState])}", name="state"),
        CheckConstraint(f"actor_kind IN {ACTOR_KINDS_SQL}", name="actor_kind"),
    )


class ReviewComment(Base):
    """One comment on a line of a task's pull request: a draft in Beacon
    until the operator submits it with a review."""

    __tablename__ = "review_comments"

    comment_id: Mapped[str] = mapped_column(Text, primary_key=True)
    task_id: Mapped[str] = mapped_column(Text, ForeignKey("tasks.task_id", ondelete="CASCADE"))
    pr_number: Mapped[int] = mapped_column(Integer)
    # The head commit the line numbers refer to.
    commit_sha: Mapped[str] = mapped_column(Text)
    path: Mapped[str] = mapped_column(Text)
    line: Mapped[int] = mapped_column(Integer)
    side: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    author_kind: Mapped[str] = mapped_column(Text)
    # The model run that drafted it (author_kind reviewer_model).
    run_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("review_runs.run_id", ondelete="SET NULL")
    )
    # The model's quote of the code the comment relies on (None for the
    # operator's drafts): what the comment was kept for.
    evidence: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text)
    # The review it was submitted with.
    review_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("code_reviews.review_id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(Timestamp)
    updated_at: Mapped[datetime] = mapped_column(Timestamp)
    submitted_at: Mapped[datetime | None] = mapped_column(Timestamp)

    __table_args__ = (
        Index("ix_review_comments_task_state", "task_id", "state"),
        CheckConstraint("line >= 1", name="line_positive"),
        CheckConstraint(f"side IN {_in([s.value for s in CommentSide])}", name="side"),
        CheckConstraint(
            f"author_kind IN {_in([a.value for a in CommentAuthor])}", name="author_kind"
        ),
        CheckConstraint(f"state IN {_in([s.value for s in CommentState])}", name="state"),
    )
