"""The jobs table as a queue: enqueue, claim, finish, fail.

Postgres is the queue (no Redis, no Celery). The trick that makes it safe
with several workers is ``FOR UPDATE SKIP LOCKED`` in ``claim``: each worker
locks the row it picks, and other workers skip locked rows instead of
waiting for them, so two workers never get the same job.

A claimed job is leased (``locked_until``). If the worker dies mid-job, the
lease runs out and another worker claims the job again, with ``attempts``
one higher. Handlers must therefore be safe to run twice.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.models import Job

# A failed job waits 2^attempts seconds before the next try, capped.
MAX_BACKOFF_SECONDS = 3600


@dataclass(frozen=True)
class ClaimedJob:
    id: int
    kind: str
    payload: dict[str, Any]
    attempts: int
    max_attempts: int


async def enqueue(
    db: AsyncSession,
    kind: str,
    payload: dict[str, Any] | None = None,
    *,
    run_after: datetime | None = None,
    dedupe_key: str | None = None,
    max_attempts: int = 5,
) -> int | None:
    """Add a job (the caller commits). With a ``dedupe_key`` that already
    exists, nothing is added and None is returned."""
    now = datetime.now(UTC)
    statement = (
        insert(Job)
        .values(
            kind=kind,
            payload=payload or {},
            dedupe_key=dedupe_key,
            run_after=run_after or now,
            max_attempts=max_attempts,
            created_at=now,
        )
        .on_conflict_do_nothing(index_elements=[Job.dedupe_key])
        .returning(Job.id)
    )
    return await db.scalar(statement)


_CLAIM = text(
    """
    UPDATE jobs
       SET locked_until = now() + make_interval(secs => :lease),
           attempts = attempts + 1
     WHERE id = (
            SELECT id FROM jobs
             WHERE finished_at IS NULL AND failed_at IS NULL
               AND run_after <= now()
               AND (locked_until IS NULL OR locked_until < now())
             ORDER BY run_after
             LIMIT 1
               FOR UPDATE SKIP LOCKED
           )
    RETURNING id, kind, payload, attempts, max_attempts
    """
)


async def claim(db: AsyncSession, lease_seconds: float) -> ClaimedJob | None:
    """Lease the oldest due job, or None if there is none (the caller commits)."""
    row = (await db.execute(_CLAIM, {"lease": lease_seconds})).one_or_none()
    if row is None:
        return None
    return ClaimedJob(
        id=row.id,
        kind=row.kind,
        payload=row.payload or {},
        attempts=row.attempts,
        max_attempts=row.max_attempts,
    )


async def finish(db: AsyncSession, job_id: int) -> None:
    await db.execute(
        text("UPDATE jobs SET finished_at = now(), locked_until = NULL WHERE id = :id"),
        {"id": job_id},
    )


async def fail(db: AsyncSession, job: ClaimedJob, error: str, *, permanent: bool = False) -> None:
    """Record a failure: retry later with backoff, or give up for good when
    the attempts are used up (or ``permanent``, e.g. no handler at all)."""
    if permanent or job.attempts >= job.max_attempts:
        await db.execute(
            text(
                "UPDATE jobs SET failed_at = now(), locked_until = NULL, last_error = :err "
                "WHERE id = :id"
            ),
            {"id": job.id, "err": error[:2000]},
        )
        return
    delay = timedelta(seconds=min(2**job.attempts, MAX_BACKOFF_SECONDS))
    await db.execute(
        text(
            "UPDATE jobs SET run_after = now() + :delay, locked_until = NULL, "
            "last_error = :err WHERE id = :id"
        ),
        {"id": job.id, "delay": delay, "err": error[:2000]},
    )
