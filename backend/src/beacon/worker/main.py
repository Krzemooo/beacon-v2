"""``beacon-worker``: the background process, and its small CLI.

    beacon-worker                     run the worker (the compose service)
    beacon-worker enqueue KIND [JSON] add a job, e.g. `enqueue sleep '{"seconds": 5}'`
    beacon-worker healthcheck         exit 0 if the worker loop ran recently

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
from datetime import UTC, datetime

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from beacon import plugins
from beacon.config import Settings, get_settings
from beacon.db import create_engine, create_session_factory
from beacon.worker import jobs
from beacon.worker.registry import handlers, schedule

log = logging.getLogger("beacon.worker")


class SchemaNotAtHead(Exception):
    pass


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

    async def schedule_due(self, now: float | None = None) -> None:
        """Enqueue each periodic job once per time slot.

        The slot number goes into ``dedupe_key``, which is unique in the
        table, so two workers enqueueing the same slot add one row.
        """
        now = time.time() if now is None else now
        async with self.sessions() as db:
            for item in schedule.values():
                slot = int(now // item.every_seconds)
                if self._scheduled.get(item.name) == slot:
                    continue
                await jobs.enqueue(db, item.name, dedupe_key=f"periodic:{item.name}:{slot}")
                self._scheduled[item.name] = slot
            await db.commit()

    async def run_once(self) -> bool:
        """Claim and run one job. False when nothing was due."""
        async with self.sessions() as db:
            job = await jobs.claim(db, self.settings.job_lease_seconds)
            await db.commit()
        if job is None:
            return False

        fn = handlers.get(job.kind)
        if fn is None:
            async with self.sessions() as db:
                await jobs.fail(db, job, f"no handler for job kind {job.kind!r}", permanent=True)
                await db.commit()
            return True

        try:
            # The handler's writes and "finished" commit together.
            async with self.sessions() as db:
                await fn(db, job.payload)
                await jobs.finish(db, job.id)
                await db.commit()
        except Exception:
            log.exception("job %s (%s) failed, attempt %s", job.id, job.kind, job.attempts)
            async with self.sessions() as db:
                await jobs.fail(db, job, traceback.format_exc(limit=5))
                await db.commit()
        return True

    def touch_heartbeat(self) -> None:
        try:
            self.settings.worker_heartbeat_file.write_text(datetime.now(UTC).isoformat())
        except OSError:
            log.warning("cannot write %s", self.settings.worker_heartbeat_file)

    async def run(self) -> None:
        log.info("worker started; job kinds: %s", ", ".join(sorted(handlers)))
        while not self.stopping.is_set():
            self.touch_heartbeat()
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


async def _enqueue(settings: Settings, kind: str, payload: str | None) -> int:
    data = json.loads(payload) if payload else {}
    if not isinstance(data, dict):
        print("payload must be a JSON object", file=sys.stderr)
        return 2
    engine = create_engine(settings.database_url)
    try:
        async with create_session_factory(engine)() as db:
            job_id = await jobs.enqueue(db, kind, data)
            await db.commit()
    finally:
        await engine.dispose()
    print(job_id)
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
    sub.add_parser("healthcheck", help="exit 0 if the worker loop ran in the last minute")
    args = parser.parse_args(argv)

    settings = get_settings()
    logging.basicConfig(level=settings.log_level, format="%(levelname)s %(name)s: %(message)s")
    plugins.load()
    if args.command == "enqueue":
        sys.exit(asyncio.run(_enqueue(settings, args.kind, args.payload)))
    if args.command == "healthcheck":
        sys.exit(healthcheck(settings))
    sys.exit(asyncio.run(_run(settings)))
