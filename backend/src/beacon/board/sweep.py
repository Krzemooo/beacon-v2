"""The lease sweep: take tasks back from sessions that went dark.

A periodic worker job (``lease_sweep``, every
``BEACON_LEASE_SWEEP_INTERVAL_SECONDS``), so it keeps running while the app
container is down. One transaction per run. A live lease is released when:

* its session has ended (``SessionEnd``): outcome ``session_ended``;
* its session has been quiet for ``stale_after`` (the board's own staleness
  rule, measured from ``greatest(claimed_at, last_event_received_at)``, with
  the threshold of the session's project, else the server default: the same
  one the session's ``stale`` flag uses, so a session the board shows as
  live never loses its task here):
  outcome ``lease_expired``;
* its brief never reached the session (the session went away first, or the
  brief expired waiting for a hook that can carry it): outcome
  ``undelivered``, and the attempt is **refunded**, because the session
  never had a go at the work.

The task then goes back to ``queued``, or to ``failed`` when its attempts are
used up. Grants are revoked and briefs cancelled on the way (``end_attempt``).

``FOR UPDATE ... SKIP LOCKED``: rows another writer (or a second worker
running the same sweep) holds are skipped, not waited for, so two sweepers
release each lease once and a sweep never deadlocks with the panel.

``now`` is a parameter (a "seam") rather than read from the clock inside, so
tests pass any moment they like instead of patching time.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import audit
from beacon.auth.principals import SYSTEM
from beacon.board import service
from beacon.config import Settings, get_settings
from beacon.domain.tasks import AssignmentOutcome, TaskStatus
from beacon.worker.registry import periodic

_DUE = text(
    """
    SELECT a.assignment_id, a.task_id, a.delivered_at, s.status AS session_status,
           EXISTS (
               SELECT 1 FROM directives d
                WHERE d.assignment_id = a.assignment_id AND d.kind = 'assign_task'
                  AND d.delivered_at IS NULL AND d.cancelled_at IS NULL
           ) AS brief_waiting
      FROM assignments a
      JOIN tasks t ON t.task_id = a.task_id
      JOIN sessions s ON s.session_id = a.session_id
      -- LEFT JOIN: a session without a project (or a project without a
      -- threshold) gives NULL, and coalesce falls back to the default.
      LEFT JOIN projects p ON p.project_id = s.project_id
     WHERE a.released_at IS NULL
       AND (
             s.status = 'done'
          OR greatest(a.claimed_at, s.last_event_received_at)
             + coalesce(p.stale_after_seconds * interval '1 second', :default_stale_after)
             < :now
          OR EXISTS (
                SELECT 1 FROM directives d
                 WHERE d.assignment_id = a.assignment_id AND d.kind = 'assign_task'
                   AND d.delivered_at IS NULL AND d.cancelled_at IS NULL
                   AND d.expires_at <= :now
             )
           )
     ORDER BY a.claimed_at
     LIMIT :limit
       FOR UPDATE OF a, t SKIP LOCKED
    """
)

# Per run; anything left over is taken by the next run a minute later.
BATCH = 200


@dataclass
class SweepReport:
    # (task_id, outcome, new task status) for every lease released.
    released: list[tuple[str, str, str]] = field(default_factory=list)


async def sweep_leases(db: AsyncSession, now: datetime, *, settings: Settings) -> SweepReport:
    """Release every lease that is due (the caller commits)."""
    report = SweepReport()
    rows = (
        await db.execute(
            _DUE, {"default_stale_after": settings.stale_after, "now": now, "limit": BATCH}
        )
    ).all()
    for row in rows:
        if row.brief_waiting and row.delivered_at is None:
            outcome = AssignmentOutcome.UNDELIVERED
        elif row.session_status == "done":
            outcome = AssignmentOutcome.SESSION_ENDED
        else:
            outcome = AssignmentOutcome.LEASE_EXPIRED
        # Already locked by the SELECT above; this only loads the row.
        task = await service.lock_task(db, row.task_id)
        released = await service.end_attempt(
            db,
            SYSTEM,
            task,
            outcome,
            # A session that ended cannot read a withdrawal; one that went
            # quiet may come back, and must learn the work is gone.
            tell_session=outcome is AssignmentOutcome.LEASE_EXPIRED,
            settings=settings,
        )
        if released is None:
            continue
        if outcome is AssignmentOutcome.UNDELIVERED:
            task.attempts = max(0, task.attempts - 1)
        task.status = TaskStatus.FAILED if task.attempts >= task.max_attempts else TaskStatus.QUEUED
        task.updated_at = now
        await db.flush()
        audit.record(
            db,
            SYSTEM,
            "task.sweep",
            target=task.task_id,
            payload={"outcome": outcome.value, "status": task.status.value},
        )
        await service.announce(db, task)
        report.released.append((task.task_id, outcome.value, task.status.value))
    return report


@periodic("lease_sweep", every=get_settings().lease_sweep_interval_seconds, timeout=30)
async def lease_sweep(db: AsyncSession, payload: dict[str, Any]) -> None:
    await sweep_leases(db, datetime.now(UTC), settings=get_settings())
