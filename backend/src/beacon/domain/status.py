"""A session's status: what its agent process is doing right now.

Plain Python, no FastAPI or SQLAlchemy imports, so the rules can be read and
tested on their own. Two things live here:

* the mapping from a Claude Code hook to a status, and
* the two flags derived from a session's timestamps: ``stale`` (the machine
  stopped reporting) and ``alerting`` (it needs you and you have not
  acknowledged it yet).

This status is *derived*, never chosen. A task's status ("how is the work
going", ``domain/tasks.py``) is a separate axis and must never be merged into
this one: the panel shows the two as separate badges.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final, Literal, get_args


class SessionStatus(StrEnum):
    # StrEnum members are real strings: SessionStatus.IDLE == "idle", and
    # they serialise to JSON and store in the database as plain text.
    IDLE = "idle"
    WORKING = "working"
    WAITING = "waiting"
    ERROR = "error"
    DONE = "done"


# Claude Code hook name -> status. The same table as the reporter's
# HOOK_STATUS. Beacon v1 trusted the status the reporter sent; v2 derives it
# here whenever it knows the hook, so a reporter with an old table cannot put
# a session into the wrong state.
HOOK_STATUS: dict[str, SessionStatus] = {
    "SessionStart": SessionStatus.IDLE,
    "UserPromptSubmit": SessionStatus.WORKING,
    "PreToolUse": SessionStatus.WORKING,
    "PostToolUse": SessionStatus.WORKING,
    "PostToolUseFailure": SessionStatus.ERROR,
    "Notification": SessionStatus.WAITING,
    # Asking whether a tool may run: the session is blocked on a human.
    "PermissionRequest": SessionStatus.WAITING,
    "Stop": SessionStatus.IDLE,
    "StopFailure": SessionStatus.ERROR,
    "SessionEnd": SessionStatus.DONE,
}

# The two kinds of "turn" message a session shows as what it is doing: what the
# human asked (``prompt``) and what the agent answered when it stopped
# (``finished``). Any other hook (a tool call, a notification) is not a turn.
TurnKind = Literal["prompt", "finished"]
TURN_KINDS: tuple[str, ...] = get_args(TurnKind)

# Hook -> turn kind: the one definition of "which hooks are turns".
HOOK_TURN_KIND: dict[str, TurnKind] = {
    "UserPromptSubmit": "prompt",
    "Stop": "finished",
}

# Statuses worth interrupting a human for. `idle` and `working` are ambient.
ALERT_STATUSES = frozenset({SessionStatus.WAITING, SessionStatus.ERROR, SessionStatus.DONE})


def status_for(hook_event_name: str | None, reported: SessionStatus) -> SessionStatus:
    """The status an event puts its session in.

    A known hook decides; an unknown or missing one falls back to what the
    reporter said, so a newer reporter that learned a new hook still works.
    """
    if hook_event_name is None:
        return reported
    return HOOK_STATUS.get(hook_event_name, reported)


def turn_kind_for(hook_event_name: str | None) -> TurnKind | None:
    """The turn kind a hook carries, or None when the hook is not a turn."""
    if hook_event_name is None:
        return None
    return HOOK_TURN_KIND.get(hook_event_name)


def is_stale(
    status: SessionStatus, last_event_received_at: datetime, now: datetime, stale_after: timedelta
) -> bool:
    """True when a live session has not reported for longer than ``stale_after``.

    Measured from Beacon's own receive time, not the event's timestamp, so a
    reporting machine with a wrong clock cannot make its sessions look fresh
    or dead. A ``done`` session is finished, not silent, so it is never stale.
    """
    if status is SessionStatus.DONE:
        return False
    return now - last_event_received_at > stale_after


# A project may set its own staleness threshold within these bounds; the
# project API validates them and a CHECK constraint on projects repeats them.
MIN_STALE_AFTER_SECONDS: Final = 60
MAX_STALE_AFTER_SECONDS: Final = 7 * 24 * 60 * 60  # a week


def effective_stale_after(project_seconds: int | None, default: timedelta) -> timedelta:
    """The threshold for a project: its own setting, or the server default
    when it has none (``None``)."""
    if project_seconds is None:
        return default
    return timedelta(seconds=project_seconds)


@dataclass(frozen=True, slots=True)
class StaleThresholds:
    """The thresholds for a batch of sessions, loaded once for the batch.

    ``overrides`` maps a project id to its own setting in seconds; a project
    that is not in it, and a session without a project, use ``default``.
    """

    default: timedelta
    # default_factory: a fresh empty dict per instance, never one shared dict.
    overrides: Mapping[str, int] = field(default_factory=dict)

    def for_project(self, project_id: str | None) -> timedelta:
        if project_id is None:
            return self.default
        return effective_stale_after(self.overrides.get(project_id), self.default)


def is_alerting(
    status: SessionStatus, last_event_received_at: datetime, acked_at: datetime | None
) -> bool:
    """True when the session needs a human and nobody has acknowledged it.

    An acknowledgement silences the session until its *next* event: any event
    received after the ack makes it count again, which is what you want when
    a session you acked as "done" starts working and then waits again.
    """
    if status not in ALERT_STATUSES:
        return False
    return acked_at is None or acked_at < last_event_received_at
