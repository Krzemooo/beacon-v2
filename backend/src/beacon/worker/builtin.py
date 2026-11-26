"""Jobs every deployment has: the heartbeat, housekeeping, and test jobs."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.config import get_settings
from beacon.models import HookOutput, Job
from beacon.realtime.bus import notify
from beacon.worker.registry import handler, periodic

DAY = 24 * 3600
# Finished and failed jobs are kept this long for debugging, then removed.
JOB_RETENTION = timedelta(days=7)


@periodic("heartbeat", every=30)
async def heartbeat(db: AsyncSession, payload: dict[str, Any]) -> None:
    """Does nothing: a finished heartbeat job *is* the signal. /api/health
    reports the newest one as ``worker_seen_at``, so the app can tell
    whether a worker is running without talking to it."""


@periodic("prune_jobs", every=DAY)
async def prune_jobs(db: AsyncSession, payload: dict[str, Any]) -> None:
    cutoff = datetime.now(UTC) - JOB_RETENTION
    await db.execute(delete(Job).where(Job.finished_at < cutoff))
    await db.execute(delete(Job).where(Job.failed_at < cutoff))


@periodic("prune_hook_outputs", every=DAY)
async def prune_hook_outputs(db: AsyncSession, payload: dict[str, Any]) -> None:
    """Stored hook answers only exist to replay a retried POST, which happens
    within seconds; a week is generous."""
    days = get_settings().hook_outputs_retention_days
    cutoff = datetime.now(UTC) - timedelta(days=days)
    await db.execute(delete(HookOutput).where(HookOutput.created_at < cutoff))


@handler("noop")
async def noop(db: AsyncSession, payload: dict[str, Any]) -> None:
    """For checking a deployment: `beacon-worker enqueue noop`."""


@handler("ping")
async def ping(db: AsyncSession, payload: dict[str, Any]) -> None:
    """For checking live updates end to end: `beacon-worker enqueue ping`
    shows up as an `event: ping` frame on every open /api/stream."""
    await notify(db, "ping", {"sent_at": datetime.now(UTC).isoformat()})


@handler("sleep")
async def sleep(db: AsyncSession, payload: dict[str, Any]) -> None:
    """For checking lease expiry: a job that takes ``seconds`` to finish."""
    await asyncio.sleep(float(payload.get("seconds", 10)))
