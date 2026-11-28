"""``beacon-worker``: the background process, and its small CLI.

    beacon-worker                     run the worker (the compose service)
    beacon-worker enqueue KIND [JSON] add a job, e.g. `enqueue sleep '{"seconds": 5}'`
        [--timeout SECONDS]           ... with its own limit per attempt
    beacon-worker healthcheck         exit 0 if the worker loop ran recently
    beacon-worker run-once KIND [JSON] run one job right here, now, and commit
        [--now DATE]                  ... as if it were DATE (jobs that read
                                      `now` from their payload, e.g. the
                                      ledger's partition job)

The worker is the same image and code as the app, started with a different
command. It never migrates the database (only the app does, at start); it
refuses to run against a schema that is not at the latest migration, since
its code would not match the tables.
"""

import argparse
import asyncio
import contextlib
import json
import logging
import signal
import sys
import time
import traceback
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Any

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from beacon import plugins
from beacon.config import Settings, get_settings
from beacon.db import create_engine, create_session_factory
from beacon.worker import jobs, presence
from beacon.worker.registry import Handler, handlers, schedule, timeouts

log = logging.getLogger("beacon.worker")

# The longest gap between two signs of life while a job runs. It has to stay
# well under the 60 s that `healthcheck` accepts.
MAX_KEEP_ALIVE_SECONDS = 15.0
# How often at most the loop writes `worker_seen_at` to the database.
SEEN_EVERY_SECONDS = 10.0


class SchemaNotAtHead(Exception):
    pass


class JobTimedOut(Exception):
    pass


async def call_with_timeout(
    fn: Handler, db: AsyncSession, payload: dict[str, Any], seconds: float
) -> None:
    """Run a handler, cancelling it after ``seconds``.

    Cancellation arrives at the handler's current ``await``, so it cannot
    interrupt code that never awaits (``time.sleep``, a long calculation).
    """
    try:
        async with asyncio.timeout(seconds) as deadline:
            await fn(db, payload)
    except TimeoutError:
        if not deadline.expired():
            raise  # the handler's own TimeoutError, not our limit
        raise JobTimedOut(f"job exceeded its timeout of {seconds:g} s") from None
    # A handler that catches the cancellation and returns is still too late.
    if deadline.expired():
        raise JobTimedOut(f"job exceeded its timeout of {seconds:g} s")


async def check_schema(db: AsyncSession, settings: Settings) -> None:
    script = ScriptDirectory.from_config(Config(str(settings.alembic_ini)))
    head = script.get_current_head()
    try:
        current = await db.scalar(text("SELECT version_num FROM alembic_version"))
    except Exception:  # no alembic_version table at all
        current = None
    if current != head:
        raise SchemaNotAtHead(f"schema not at head (database {current}, code {head})")


class Worker:
    """One worker loop. Several may run against one database."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], settings: Settings) -> None:
        self.sessions = sessions
        self.settings = settings
        self.stopping = asyncio.Event()
        # Last slot scheduled per periodic job, so the INSERT runs once per
        # slot rather than on every loop.
        self._scheduled: dict[str, int] = {}
        # time.monotonic() of the last `worker_seen_at` write.
        self._seen_at = float("-inf")

    async def schedule_due(self, now: float | None = None) -> None:
        """Enqueue each periodic job once per time slot.

        The slot number goes into ``dedupe_key``, which is unique in the
        table, so two workers enqueueing the same slot add one row.
        """
        now = time.time() if now is None else now
        added: dict[str, int] = {}
        async with self.sessions() as db:
            for item in schedule.values():
                if not item.when(self.settings):
                    continue
                slot = int(now // item.every_seconds)
                if self._scheduled.get(item.name) == slot:
                    continue
                await jobs.enqueue(db, item.name, dedupe_key=f"periodic:{item.name}:{slot}")
                added[item.name] = slot
            await db.commit()
        # Remembered only after the commit: if it fails, the rows do not exist
        # and the next loop has to try these slots again.
        self._scheduled.update(added)

    async def run_once(self) -> bool:
        """Claim and run one job. False when nothing was due."""
        async with self.sessions() as db:
            exhausted = await jobs.fail_exhausted(db)
            job = await jobs.claim(db, self.settings.job_lease_seconds)
            await db.commit()
        for job_id, kind in exhausted:
            log.error("job %s (%s) failed: %s", job_id, kind, jobs.LEASE_EXPIRED_ERROR)
        if job is None:
            return False

        fn = handlers.get(job.kind)
        if fn is None:
            async with self.sessions() as db:
                await jobs.fail(db, job, f"no handler for job kind {job.kind!r}", permanent=True)
                await db.commit()
            return True

        # The job's own limit, else its kind's, else the setting.
        timeout = job.timeout_seconds or timeouts.get(job.kind) or self.settings.job_timeout_seconds
        try:
            # The handler's writes and "finished" commit together.
            async with self._keeping_alive(job), self.sessions() as db:
                await call_with_timeout(fn, db, job.payload, timeout)
                if await jobs.finish(db, job):
                    await db.commit()
                else:
                    # Leaving the session without a commit rolls everything back.
                    log.warning(
                        "job %s (%s) is no longer leased to this worker; its changes are discarded",
                        job.id,
                        job.kind,
                    )
        except Exception:
            log.exception("job %s (%s) failed, attempt %s", job.id, job.kind, job.attempts)
            async with self.sessions() as db:
                await jobs.fail(db, job, traceback.format_exc(limit=5))
                await db.commit()
        return True

    # A handler runs inside the loop, so the loop cannot report or renew
    # anything until it returns. This context manager starts a second asyncio
    # task that does both while the body of the `async with` runs. The two
    # tasks share one thread: the second one gets to run whenever the handler
    # is waiting at an `await`. A handler that blocks (time.sleep, heavy CPU
    # work) stops it too, and the healthcheck then fails, as it should.
    @contextlib.asynccontextmanager
    async def _keeping_alive(self, job: jobs.ClaimedJob) -> AsyncGenerator[None]:
        done = asyncio.Event()
        task = asyncio.create_task(self._keep_alive(job, done))
        try:
            yield
        finally:
            # Ask the task to end rather than cancel it, so a renewal in
            # flight is not cut off halfway through its transaction.
            done.set()
            await task

    async def _keep_alive(self, job: jobs.ClaimedJob, done: asyncio.Event) -> None:
        lease = self.settings.job_lease_seconds
        # A third of the lease: one failed renewal still leaves time for another.
        interval = min(lease / 3, MAX_KEEP_ALIVE_SECONDS)
        while True:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(done.wait(), timeout=interval)
            if done.is_set():
                return
            await self.beat()
            try:
                async with self.sessions() as db:
                    renewed = await jobs.renew(db, job, lease)
                    await db.commit()
            except Exception:
                log.warning("cannot renew the lease of job %s", job.id, exc_info=True)
                continue
            if not renewed:
                # Stop renewing: it can never succeed again. This also happens
                # on a normal finish (a renewal that waited for finish()'s row
                # lock sees the job done), so it is not a warning here; the
                # worker warns when its own finish() finds the lease lost.
                log.info("job %s (%s): lease renewal stopped", job.id, job.kind)
                return

    async def beat(self) -> None:
        """Show that the worker is alive: the file for Docker's healthcheck on
        every call, the database row for the app every few seconds."""
        self.touch_heartbeat()
        if time.monotonic() - self._seen_at < SEEN_EVERY_SECONDS:
            return
        try:
            async with self.sessions() as db:
                await presence.record_seen(db)
                await db.commit()
        except Exception:
            log.warning("cannot record the worker heartbeat", exc_info=True)
            return
        self._seen_at = time.monotonic()

    def touch_heartbeat(self) -> None:
        try:
            self.settings.worker_heartbeat_file.write_text(datetime.now(UTC).isoformat())
        except OSError:
            log.warning("cannot write %s", self.settings.worker_heartbeat_file)

    async def run(self) -> None:
        log.info("worker started; job kinds: %s", ", ".join(sorted(handlers)))
        while not self.stopping.is_set():
            await self.beat()
            try:
                await self.schedule_due()
                worked = await self.run_once()
            except Exception:
                # A database blip must not kill the process; try again soon.
                log.exception("worker loop error")
                worked = False
            if not worked:
                # Sleep, but wake at once on SIGTERM: wait for the stop event
                # with a timeout, and treat the timeout as "time to poll".
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        self.stopping.wait(), timeout=self.settings.worker_poll_seconds
                    )
        log.info("worker stopped")


async def _run(settings: Settings) -> int:
    engine = create_engine(settings.database_url)
    sessions = create_session_factory(engine)
    try:
        async with sessions() as db:
            await check_schema(db, settings)
        worker = Worker(sessions, settings)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            # Stop claiming new jobs; the one running finishes first.
            loop.add_signal_handler(sig, worker.stopping.set)
        await worker.run()
        return 0
    except SchemaNotAtHead as exc:
        log.error("%s; start the app (it migrates) and retry", exc)
        return 1
    finally:
        await engine.dispose()


async def _enqueue(
    settings: Settings, kind: str, payload: str | None, timeout_seconds: float | None = None
) -> int:
    data = json.loads(payload) if payload else {}
    if not isinstance(data, dict):
        print("payload must be a JSON object", file=sys.stderr)
        return 2
    if timeout_seconds is not None:
        try:
            jobs.check_timeout(timeout_seconds)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 2
    engine = create_engine(settings.database_url)
    try:
        async with create_session_factory(engine)() as db:
            job_id = await jobs.enqueue(db, kind, data, timeout_seconds=timeout_seconds)
            await db.commit()
    finally:
        await engine.dispose()
    print(job_id)
    return 0


async def _run_once(settings: Settings, kind: str, payload: str | None, now: str | None) -> int:
    """Run one handler in this process, outside the queue: for operators
    checking a job, and for acceptance checks that need a chosen date."""
    data = json.loads(payload) if payload else {}
    if not isinstance(data, dict):
        print("payload must be a JSON object", file=sys.stderr)
        return 2
    if now is not None:
        data["now"] = now
    fn = handlers.get(kind)
    if fn is None:
        print(
            f"no handler for job kind {kind!r}; known: {', '.join(sorted(handlers))}",
            file=sys.stderr,
        )
        return 2
    engine = create_engine(settings.database_url)
    try:
        async with create_session_factory(engine)() as db:
            await check_schema(db, settings)
            await fn(db, data)
            await db.commit()
    except SchemaNotAtHead as exc:
        print(exc, file=sys.stderr)
        return 1
    finally:
        await engine.dispose()
    print(f"{kind}: done")
    return 0


def healthcheck(settings: Settings, max_age_seconds: float = 60) -> int:
    try:
        age = time.time() - settings.worker_heartbeat_file.stat().st_mtime
    except OSError:
        return 1
    return 0 if age < max_age_seconds else 1


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="beacon-worker", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command")
    enqueue = sub.add_parser("enqueue", help="add a job")
    enqueue.add_argument("kind")
    enqueue.add_argument("payload", nargs="?", help="JSON object")
    enqueue.add_argument("--timeout", type=float, help="seconds one attempt may run")
    sub.add_parser("healthcheck", help="exit 0 if the worker loop ran in the last minute")
    run_once = sub.add_parser("run-once", help="run one job now, in this process")
    run_once.add_argument("kind")
    run_once.add_argument("payload", nargs="?", help="JSON object")
    run_once.add_argument("--now", help="the date (or ISO datetime) the job should assume")
    args = parser.parse_args(argv)

    settings = get_settings()
    logging.basicConfig(level=settings.log_level, format="%(levelname)s %(name)s: %(message)s")
    plugins.load()
    if args.command == "enqueue":
        sys.exit(asyncio.run(_enqueue(settings, args.kind, args.payload, args.timeout)))
    if args.command == "healthcheck":
        sys.exit(healthcheck(settings))
    if args.command == "run-once":
        sys.exit(asyncio.run(_run_once(settings, args.kind, args.payload, args.now)))
    sys.exit(asyncio.run(_run(settings)))
