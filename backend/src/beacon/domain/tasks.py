"""A task's status: how the work is going. Chosen, never derived.

Plain Python, no FastAPI or SQLAlchemy imports, like ``domain/status.py``.

**Orthogonal to ``SessionStatus``.** A session's status is derived from its
hooks and means "what is this agent process doing right now"; Beacon never
chooses it. A task's status is chosen, by a human on the panel, by a confirmed
chat action, or by the worker session reporting its result, and means "how is
the work going". A session can be ``working`` on a task that is ``blocked``,
and an ``idle`` session says nothing about whether its task is ``done``.
Merging the two would make both unreadable, so the panel always shows them as
two separate badges.

The transition table is ported from Beacon v1 (``backend/status.py``), with
two changes for v2:

* ``review`` is no longer a *held* state. In v1 nothing swept leases, so a
  task waiting for review could keep its session. In v2 the lease sweep would
  requeue a reviewed task as soon as its session went quiet, so reaching
  ``review`` ends the attempt (the assignment's outcome is ``review``), and
  ``review -> in_progress`` is gone: sending work back is ``review -> queued``
  and a fresh assignment.
* ``assigned -> review`` and ``blocked -> review`` exist, so a worker session
  that finishes can always report ``done`` (which lands in ``review``),
  whichever held state its task was in.
"""

from enum import StrEnum


class TaskStatus(StrEnum):
    QUEUED = "queued"
    ASSIGNED = "assigned"
    IN_PROGRESS = "in_progress"
    BLOCKED = "blocked"
    REVIEW = "review"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


# Nothing leaves these. Reopening finished work is a new task, not a
# transition, because a task carries exactly one result and one attempt count.
TERMINAL_TASK_STATUSES: frozenset[TaskStatus] = frozenset({TaskStatus.DONE, TaskStatus.CANCELLED})

# The states in which a session holds the task: exactly when a live
# assignment (a lease) exists. Leaving them ends the attempt.
HELD_TASK_STATUSES: frozenset[TaskStatus] = frozenset(
    {TaskStatus.ASSIGNED, TaskStatus.IN_PROGRESS, TaskStatus.BLOCKED}
)

# The state machine, as an explicit table rather than a pile of `if`s: one
# lookup answers "may this task move there?", and the table is what a reader
# (or a test) checks. Every held state can reach QUEUED (a release: the work
# goes back on the board) and FAILED -> QUEUED is a retry, which is why
# `attempts` is bounded by `max_attempts`.
TASK_TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.QUEUED: frozenset({TaskStatus.ASSIGNED, TaskStatus.CANCELLED}),
    TaskStatus.ASSIGNED: frozenset(
        {
            TaskStatus.IN_PROGRESS,
            TaskStatus.BLOCKED,
            TaskStatus.REVIEW,
            TaskStatus.QUEUED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
        }
    ),
    TaskStatus.IN_PROGRESS: frozenset(
        {
            TaskStatus.BLOCKED,
            TaskStatus.REVIEW,
            TaskStatus.DONE,
            TaskStatus.QUEUED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
        }
    ),
    TaskStatus.BLOCKED: frozenset(
        {
            TaskStatus.IN_PROGRESS,
            TaskStatus.REVIEW,
            TaskStatus.QUEUED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
        }
    ),
    TaskStatus.REVIEW: frozenset(
        {TaskStatus.DONE, TaskStatus.QUEUED, TaskStatus.FAILED, TaskStatus.CANCELLED}
    ),
    TaskStatus.DONE: frozenset(),
    TaskStatus.FAILED: frozenset({TaskStatus.QUEUED, TaskStatus.CANCELLED}),
    TaskStatus.CANCELLED: frozenset(),
}


def can_move(current: TaskStatus, target: TaskStatus) -> bool:
    """True if the table allows ``current -> target`` (staying put is not a move)."""
    return target in TASK_TRANSITIONS[current]


# Why an assignment ended. Stored on the assignment, so the attempt history
# reads as what actually happened to each try.
class AssignmentOutcome(StrEnum):
    RELEASED = "released"  # a human took the work back
    LEASE_EXPIRED = "lease_expired"  # the session went quiet for `stale_after`
    SESSION_ENDED = "session_ended"  # the session finished (SessionEnd)
    UNDELIVERED = "undelivered"  # the brief never reached the session
    REVIEW = "review"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


# The outcome recorded when a task leaves the held states for `target`.
OUTCOME_FOR_STATUS: dict[TaskStatus, AssignmentOutcome] = {
    TaskStatus.QUEUED: AssignmentOutcome.RELEASED,
    TaskStatus.REVIEW: AssignmentOutcome.REVIEW,
    TaskStatus.DONE: AssignmentOutcome.DONE,
    TaskStatus.FAILED: AssignmentOutcome.FAILED,
    TaskStatus.CANCELLED: AssignmentOutcome.CANCELLED,
}
