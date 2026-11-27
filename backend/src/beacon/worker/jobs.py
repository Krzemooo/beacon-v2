"""The jobs table as a queue: enqueue, claim, finish, fail.

Postgres is the queue (no Redis, no Celery). The trick that makes it safe
with several workers is ``FOR UPDATE SKIP LOCKED`` in ``claim``: each worker
locks the row it picks, and other workers skip locked rows instead of
waiting for them, so two workers never get the same job.

A claimed job is leased (``locked_until``), and the worker renews the lease
while the handler runs. If the worker dies mid-job, the renewals stop, the
lease runs out and another worker claims the job again, with ``attempts``
one higher. Handlers must therefore be safe to run twice. A job whose lease
runs out on its last attempt is marked failed instead.

``attempts`` also identifies a claim: it grows every time a job is claimed.
``renew``, ``finish`` and ``fail`` only act while it is unchanged, so a worker
that lost its lease cannot overwrite what the new owner is doing.
"""

import math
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
    timeout_seconds: float | None = None


def check_timeout(seconds: float) -> float:
    """``seconds`` if it can be a job timeout, else ValueError."""
    if not (math.isfinite(seconds) and seconds > 0):
        raise ValueError(f"a job timeout must be a positive number of seconds, not {seconds}")
    return seconds


async def enqueue(
    db: AsyncSession,
    kind: str,
    payload: dict[str, Any] | None = None,
    *,
    run_after: datetime | None = None,
    dedupe_key: str | None = None,
    max_attempts: int = 5,
    timeout_seconds: float | None = None,
) -> int | None:
    """Add a job (the caller commits). With a ``dedupe_key`` that already
    exists, nothing is added and None is returned. ``timeout_seconds`` limits
    each attempt of this one job; without it the kind's default applies."""
    if timeout_seconds is not None:
        check_timeout(timeout_seconds)
    now = datetime.now(UTC)
    statement = (
        insert(Job)
        .values(
            kind=kind,
            payload=payload or {},
            dedupe_key=dedupe_key,
            run_after=run_after or now,
            max_attempts=max_attempts,
            timeout_seconds=timeout_seconds,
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
               AND attempts < max_attempts
               AND run_after <= now()
               AND (locked_until IS NULL OR locked_until < now())
             ORDER BY run_after
             LIMIT 1
               FOR UPDATE SKIP LOCKED
           )
    RETURNING id, kind, payload, attempts, max_attempts, timeout_seconds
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
        timeout_seconds=row.timeout_seconds,
    )


# fail() covers a handler that raises. A job that takes its whole process down
# (out of memory, a crash) never gets there: only its lease runs out. Without
# this, such a job would have to be either retried forever or left open forever.
_FAIL_EXHAUSTED = text(
    """
    UPDATE jobs
       SET failed_at = now(), locked_until = NULL, last_error = :err
     WHERE id IN (
            SELECT id FROM jobs
             WHERE finished_at IS NULL AND failed_at IS NULL
               AND attempts >= max_attempts
               AND (locked_until IS NULL OR locked_until < now())
               FOR UPDATE SKIP LOCKED
           )
    RETURNING id, kind
    """
)
LEASE_EXPIRED_ERROR = "lease expired on the last attempt (the worker died or lost the database)"


async def fail_exhausted(db: AsyncSession) -> list[tuple[int, str]]:
    """Give up on jobs with no attempts and no live lease left; returns their
    (id, kind) (the caller commits)."""
    result = await db.execute(_FAIL_EXHAUSTED, {"err": LEASE_EXPIRED_ERROR})
    return [(row.id, row.kind) for row in result]


# True only while the job is still open and still held by this claim. Part of
# the UPDATE itself, so the check and the write cannot be separated by another
# worker's claim.
_OWNED = "id = :id AND attempts = :attempts AND finished_at IS NULL AND failed_at IS NULL"


async def _update_owned(
    db: AsyncSession, job: ClaimedJob, changes: str, values: dict[str, Any]
) -> bool:
    """Apply ``changes`` (a constant SQL fragment) if the claim still holds."""
    updated = await db.scalar(
        text(f"UPDATE jobs SET {changes} WHERE {_OWNED} RETURNING id"),
        {**values, "id": job.id, "attempts": job.attempts},
    )
    return updated is not None


async def renew(db: AsyncSession, job: ClaimedJob, lease_seconds: float) -> bool:
    """Push the lease of a running job further out (the caller commits).

    False when the job is no longer this claim's: it has ended, or the lease
    ran out and someone claimed it again.
    """
    return await _update_owned(
        db,
        job,
        "locked_until = now() + make_interval(secs => :lease)",
        {"lease": lease_seconds},
    )


async def finish(db: AsyncSession, job: ClaimedJob) -> bool:
    """Mark the job done (the caller commits). False, and nothing changes,
    when the job is no longer this claim's."""
    return await _update_owned(db, job, "finished_at = now(), locked_until = NULL", {})


async def fail(db: AsyncSession, job: ClaimedJob, error: str, *, permanent: bool = False) -> bool:
    """Record a failure: retry later with backoff, or give up for good when
    the attempts are used up (or ``permanent``, e.g. no handler at all).
    False, and nothing changes, when the job is no longer this claim's."""
    if permanent or job.attempts >= job.max_attempts:
        return await _update_owned(
            db,
            job,
            "failed_at = now(), locked_until = NULL, last_error = :err",
            {"err": error[:2000]},
        )
    delay = timedelta(seconds=min(2**job.attempts, MAX_BACKOFF_SECONDS))
    return await _update_owned(
        db,
        job,
        "run_after = now() + :delay, locked_until = NULL, last_error = :err",
        {"delay": delay, "err": error[:2000]},
    )
