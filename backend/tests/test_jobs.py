"""The jobs queue and the worker loop (beacon/worker), on a real Postgres:
SKIP LOCKED and lease expiry are database behaviour a fake would not have."""

import asyncio
import contextlib
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from beacon import plugins
from beacon.config import Settings
from beacon.db import create_engine, create_session_factory
from beacon.models import Job, WorkerHeartbeat
from beacon.worker import jobs
from beacon.worker.main import SchemaNotAtHead, Worker, check_schema, healthcheck
from beacon.worker.registry import handler, handlers, schedule, timeouts
from tests.conftest import run_migrations

# The built-in job kinds register on import, as they do in the worker.
plugins.load()


@asynccontextmanager
async def sessions(settings: Settings) -> AsyncGenerator[async_sessionmaker[AsyncSession]]:
    engine = create_engine(settings.database_url)
    try:
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


def run(
    settings: Settings, work: Callable[[async_sessionmaker[AsyncSession]], Awaitable[Any]]
) -> Any:
    async def go() -> Any:
        async with sessions(settings) as factory:
            return await work(factory)

    return asyncio.run(go())


async def add(factory: async_sessionmaker[AsyncSession], kind: str, **kw: Any) -> int | None:
    async with factory() as db:
        job_id = await jobs.enqueue(db, kind, **kw)
        await db.commit()
        return job_id


async def row(factory: async_sessionmaker[AsyncSession], job_id: int) -> Job:
    async with factory() as db:
        return await db.get_one(Job, job_id)


def test_two_claimers_never_get_the_same_job(settings: Settings) -> None:
    async def work(_: async_sessionmaker[AsyncSession]) -> list[int]:
        # Two engines: two independent connections, as two workers would have.
        async with sessions(settings) as a, sessions(settings) as b:
            for _ in range(10):
                await add(a, "noop")

            async def drain(factory: async_sessionmaker[AsyncSession]) -> list[int]:
                got = []
                while True:
                    async with factory() as db:
                        job = await jobs.claim(db, 60)
                        await db.commit()
                    if job is None:
                        return got
                    got.append(job.id)

            first, second = await asyncio.gather(drain(a), drain(b))
            return first + second

    claimed = run(settings, work)
    assert len(claimed) == 10
    assert len(set(claimed)) == 10


def test_an_expired_lease_is_claimed_again(settings: Settings) -> None:
    async def work(factory: async_sessionmaker[AsyncSession]) -> tuple[Any, Any, Any]:
        await add(factory, "noop")
        async with factory() as db:
            first = await jobs.claim(db, 0.2)
            await db.commit()
        async with factory() as db:
            while_locked = await jobs.claim(db, 0.2)
            await db.commit()
        await asyncio.sleep(0.3)
        async with factory() as db:
            again = await jobs.claim(db, 0.2)
            await db.commit()
        return first, while_locked, again

    first, while_locked, again = run(settings, work)
    assert while_locked is None
    assert again.id == first.id
    assert (first.attempts, again.attempts) == (1, 2)


def test_a_failure_backs_off_then_gives_up(settings: Settings) -> None:
    async def work(factory: async_sessionmaker[AsyncSession]) -> tuple[Any, Any, Job]:
        job_id = await add(factory, "noop", max_attempts=2)
        assert job_id is not None
        async with factory() as db:
            job = await jobs.claim(db, 60)
            assert job is not None
            await jobs.fail(db, job, "first")
            await db.commit()
        async with factory() as db:
            too_early = await jobs.claim(db, 60)  # backing off 2^1 s
            await db.commit()
        async with factory() as db:
            await db.execute(text("UPDATE jobs SET run_after = now()"))
            retry = await jobs.claim(db, 60)
            assert retry is not None
            await jobs.fail(db, retry, "second")
            await db.commit()
        return too_early, retry, await row(factory, job_id)

    too_early, retry, final = run(settings, work)
    assert too_early is None
    assert retry.attempts == 2
    assert final.failed_at is not None
    assert final.last_error == "second"


def test_a_dedupe_key_adds_one_job(settings: Settings) -> None:
    async def work(factory: async_sessionmaker[AsyncSession]) -> tuple[Any, Any]:
        return await add(factory, "noop", dedupe_key="k"), await add(
            factory, "noop", dedupe_key="k"
        )

    first, second = run(settings, work)
    assert first is not None
    assert second is None


def test_two_workers_schedule_each_periodic_job_once(settings: Settings) -> None:
    async def work(factory: async_sessionmaker[AsyncSession]) -> int:
        one, two = Worker(factory, settings), Worker(factory, settings)
        await asyncio.gather(one.schedule_due(now=1000.0), two.schedule_due(now=1000.0))
        await one.schedule_due(now=1001.0)  # same slots: nothing new
        async with factory() as db:
            return await db.scalar(select(func.count()).select_from(Job)) or 0

    assert run(settings, work) == len([p for p in schedule.values() if p.when(settings)])


@pytest.fixture
def test_handlers() -> Any:
    """Register job kinds for one test, then remove them."""
    added: list[str] = []

    def register(
        kind: str,
        fn: Callable[[AsyncSession, dict[str, Any]], Awaitable[None]],
        timeout: float | None = None,
    ) -> None:
        handler(kind, timeout=timeout)(fn)
        added.append(kind)

    yield register
    for kind in added:
        handlers.pop(kind)
        timeouts.pop(kind, None)


def test_run_once_finishes_retries_and_rolls_back(settings: Settings, test_handlers: Any) -> None:
    async def write_then_fail(db: AsyncSession, payload: dict[str, Any]) -> None:
        await db.execute(
            text("INSERT INTO jobs (kind, run_after, created_at) VALUES ('ghost', now(), now())")
        )
        raise RuntimeError("handler broke")

    test_handlers("test_fail", write_then_fail)

    async def work(factory: async_sessionmaker[AsyncSession]) -> tuple[Job, Job, Job, int]:
        worker = Worker(factory, settings)
        ok = await add(factory, "noop")
        bad = await add(factory, "test_fail")
        unknown = await add(factory, "no_such_kind")
        while await worker.run_once():
            pass
        async with factory() as db:
            ghosts = await db.scalar(select(func.count()).where(Job.kind == "ghost")) or 0
        return await row(factory, ok), await row(factory, bad), await row(factory, unknown), ghosts  # type: ignore[arg-type]

    ok, bad, unknown, ghosts = run(settings, work)
    assert ok.finished_at is not None
    assert bad.finished_at is None and bad.failed_at is None  # will retry
    assert "handler broke" in (bad.last_error or "")
    assert ghosts == 0  # the failed handler's write was rolled back
    assert unknown.failed_at is not None
    assert "no handler" in (unknown.last_error or "")


def test_a_job_that_keeps_killing_its_worker_is_given_up(settings: Settings) -> None:
    async def work(factory: async_sessionmaker[AsyncSession]) -> tuple[Any, Any, Any, Job]:
        job_id = await add(factory, "noop", max_attempts=1)
        assert job_id is not None
        async with factory() as db:
            await jobs.claim(db, 0.2)  # and the worker dies: no finish, no fail
            await db.commit()
        async with factory() as db:
            while_leased = await jobs.fail_exhausted(db)
            await db.commit()
        await asyncio.sleep(0.3)
        async with factory() as db:
            claimed = await jobs.claim(db, 60)
            given_up = await jobs.fail_exhausted(db)
            await db.commit()
        return while_leased, claimed, given_up, await row(factory, job_id)

    while_leased, claimed, given_up, final = run(settings, work)
    assert while_leased == []  # the last attempt may still be running
    assert claimed is None
    assert given_up == [(final.id, "noop")]
    assert final.failed_at is not None
    assert final.attempts == 1
    assert final.last_error == jobs.LEASE_EXPIRED_ERROR


def test_a_long_job_keeps_its_lease_and_the_healthcheck(
    settings: Settings, tmp_path: Path, test_handlers: Any
) -> None:
    configured = settings.model_copy(
        update={"worker_heartbeat_file": tmp_path / "hb", "job_lease_seconds": 0.6}
    )

    async def slow(db: AsyncSession, payload: dict[str, Any]) -> None:
        await asyncio.sleep(1.5)  # longer than two leases

    test_handlers("test_slow", slow)

    async def work(factory: async_sessionmaker[AsyncSession]) -> tuple[Any, int, Any, Job]:
        job_id = await add(factory, "test_slow")
        assert job_id is not None
        running = asyncio.create_task(Worker(factory, configured).run_once())
        await asyncio.sleep(1.0)  # past the first lease
        async with factory() as db:
            stolen = await jobs.claim(db, 60)
            await db.commit()
        # run_once() alone never touches the file, only the keep-alive task does.
        health = healthcheck(configured)
        async with factory() as db:
            seen = await db.get(WorkerHeartbeat, 1)
        assert not running.done()
        await running
        return stolen, health, seen, await row(factory, job_id)

    stolen, health, seen, final = run(configured, work)
    assert stolen is None
    assert seen is not None
    assert health == 0
    assert final.finished_at is not None
    assert final.attempts == 1


def test_only_the_current_claim_renews_a_lease(settings: Settings) -> None:
    async def work(factory: async_sessionmaker[AsyncSession]) -> tuple[bool, bool, bool]:
        await add(factory, "noop")
        async with factory() as db:
            first = await jobs.claim(db, 0.1)
            await db.commit()
        await asyncio.sleep(0.2)
        async with factory() as db:
            second = await jobs.claim(db, 60)
            assert first is not None and second is not None
            stale = await jobs.renew(db, first, 60)
            current = await jobs.renew(db, second, 60)
            await jobs.finish(db, second)
            ended = await jobs.renew(db, second, 60)
            await db.commit()
        return stale, current, ended

    assert run(settings, work) == (False, True, False)


def test_a_slot_whose_commit_failed_is_scheduled_again(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken_commit(self: AsyncSession) -> None:
        raise ConnectionError("database went away")

    async def work(factory: async_sessionmaker[AsyncSession]) -> int:
        worker = Worker(factory, settings)
        with monkeypatch.context() as patch:
            patch.setattr(AsyncSession, "commit", broken_commit)
            with pytest.raises(ConnectionError):
                await worker.schedule_due(now=1000.0)
        await worker.schedule_due(now=1001.0)  # same slots, database back
        async with factory() as db:
            return await db.scalar(select(func.count()).select_from(Job)) or 0

    assert run(settings, work) == len([p for p in schedule.values() if p.when(settings)])


@pytest.mark.parametrize(
    ("job_timeout", "kind_timeout", "default_timeout"),
    [
        (0.2, 30.0, 30.0),  # the job's own limit wins over the kind's
        (None, 0.2, 30.0),  # the kind's wins over the setting
        (None, None, 0.2),  # the setting applies when nothing else does
    ],
)
def test_a_job_that_runs_too_long_is_cancelled(
    settings: Settings,
    test_handlers: Any,
    job_timeout: float | None,
    kind_timeout: float | None,
    default_timeout: float,
) -> None:
    configured = settings.model_copy(update={"job_timeout_seconds": default_timeout})

    async def hang(db: AsyncSession, payload: dict[str, Any]) -> None:
        await db.execute(
            text("INSERT INTO jobs (kind, run_after, created_at) VALUES ('ghost', now(), now())")
        )
        # Cancelled in the middle of a query, the awkward place to be.
        await db.execute(text("SELECT pg_sleep(10)"))

    test_handlers("test_hang", hang, kind_timeout)

    async def work(factory: async_sessionmaker[AsyncSession]) -> tuple[Job, int, float]:
        job_id = await add(factory, "test_hang", timeout_seconds=job_timeout)
        assert job_id is not None
        started = time.monotonic()
        await Worker(factory, configured).run_once()
        took = time.monotonic() - started
        async with factory() as db:
            ghosts = await db.scalar(select(func.count()).where(Job.kind == "ghost")) or 0
        return await row(factory, job_id), ghosts, took

    final, ghosts, took = run(configured, work)
    assert took < 5
    assert final.finished_at is None and final.failed_at is None  # will retry
    assert "exceeded its timeout of 0.2 s" in (final.last_error or "")
    assert ghosts == 0


def test_swallowing_the_cancellation_does_not_beat_the_timeout(
    settings: Settings, test_handlers: Any
) -> None:
    async def stubborn(db: AsyncSession, payload: dict[str, Any]) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.sleep(10)

    test_handlers("test_stubborn", stubborn, 0.1)

    async def work(factory: async_sessionmaker[AsyncSession]) -> Job:
        job_id = await add(factory, "test_stubborn")
        assert job_id is not None
        await Worker(factory, settings).run_once()
        return await row(factory, job_id)

    final = run(settings, work)
    assert final.finished_at is None
    assert "exceeded its timeout" in (final.last_error or "")


def test_a_handlers_own_timeout_error_is_reported_as_such(
    settings: Settings, test_handlers: Any
) -> None:
    async def inner(db: AsyncSession, payload: dict[str, Any]) -> None:
        raise TimeoutError("the other service did not answer")

    test_handlers("test_inner_timeout", inner)

    async def work(factory: async_sessionmaker[AsyncSession]) -> Job:
        job_id = await add(factory, "test_inner_timeout")
        assert job_id is not None
        await Worker(factory, settings).run_once()
        return await row(factory, job_id)

    error = run(settings, work).last_error or ""
    assert "the other service did not answer" in error
    assert "exceeded its timeout" not in error


@pytest.mark.parametrize("seconds", [0, -1, float("nan"), float("inf")])
def test_a_timeout_must_be_a_positive_number(settings: Settings, seconds: float) -> None:
    async def work(factory: async_sessionmaker[AsyncSession]) -> None:
        await add(factory, "noop", timeout_seconds=seconds)

    with pytest.raises(ValueError, match="positive number"):
        run(settings, work)


def test_a_stale_claim_cannot_finish_or_fail_a_job(settings: Settings) -> None:
    async def work(factory: async_sessionmaker[AsyncSession]) -> tuple[bool, bool, Job]:
        job_id = await add(factory, "noop")
        assert job_id is not None
        async with factory() as db:
            first = await jobs.claim(db, 0.1)
            await db.commit()
        await asyncio.sleep(0.2)
        async with factory() as db:
            await jobs.claim(db, 60)  # a second worker takes over
            await db.commit()
        async with factory() as db:
            assert first is not None
            finished = await jobs.finish(db, first)
            failed = await jobs.fail(db, first, "too late", permanent=True)
            await db.commit()
        return finished, failed, await row(factory, job_id)

    finished, failed, final = run(settings, work)
    assert (finished, failed) == (False, False)
    assert final.finished_at is None and final.failed_at is None
    assert final.locked_until is not None  # the new owner's lease is untouched
    assert final.last_error is None


def test_a_worker_that_lost_its_job_discards_its_writes(
    settings: Settings, test_handlers: Any
) -> None:
    async def overtaken(db: AsyncSession, payload: dict[str, Any]) -> None:
        await db.execute(
            text("INSERT INTO jobs (kind, run_after, created_at) VALUES ('ghost', now(), now())")
        )
        # What a second worker's claim does, committed on its own connection.
        async with sessions(settings) as other, other() as elsewhere:
            await elsewhere.execute(
                text("UPDATE jobs SET attempts = attempts + 1 WHERE kind = 'test_overtaken'")
            )
            await elsewhere.commit()

    test_handlers("test_overtaken", overtaken)

    async def work(factory: async_sessionmaker[AsyncSession]) -> tuple[Job, int]:
        job_id = await add(factory, "test_overtaken")
        assert job_id is not None
        await Worker(factory, settings).run_once()
        async with factory() as db:
            ghosts = await db.scalar(select(func.count()).where(Job.kind == "ghost")) or 0
        return await row(factory, job_id), ghosts

    final, ghosts = run(settings, work)
    assert final.finished_at is None
    assert ghosts == 0


def test_health_reports_when_a_worker_was_last_seen(client: TestClient, settings: Settings) -> None:
    assert client.get("/api/health").json()["worker_seen_at"] is None

    async def work(factory: async_sessionmaker[AsyncSession]) -> None:
        await Worker(factory, settings).beat()

    run(settings, work)
    assert client.get("/api/health").json()["worker_seen_at"] is not None


def test_the_worker_refuses_an_old_schema(settings: Settings) -> None:
    async def check(factory: async_sessionmaker[AsyncSession]) -> None:
        async with factory() as db:
            await check_schema(db, settings)

    run(settings, check)  # at head: fine
    run_migrations(settings.database_url, "0003", downgrade=True)
    try:
        with pytest.raises(SchemaNotAtHead, match="schema not at head"):
            run(settings, check)
    finally:
        run_migrations(settings.database_url, "head")


def test_an_unreachable_database_is_not_reported_as_an_old_schema(settings: Settings) -> None:
    # "schema not at head (database None)" would send an operator to run
    # migrations when the real problem is that the database cannot be reached.
    unreachable = settings.model_copy(
        update={"database_url": "postgresql+asyncpg://beacon:beacon@127.0.0.1:1/beacon"}
    )

    async def check(factory: async_sessionmaker[AsyncSession]) -> None:
        async with factory() as db:
            await check_schema(db, settings)

    with pytest.raises(Exception) as info:  # noqa: PT011 (the type is the driver's)
        asyncio.run(_with_sessions(unreachable, check))
    assert not isinstance(info.value, SchemaNotAtHead)


async def _with_sessions(
    settings: Settings, work: Callable[[async_sessionmaker[AsyncSession]], Awaitable[Any]]
) -> Any:
    async with sessions(settings) as factory:
        return await work(factory)


def test_healthcheck_reads_the_heartbeat_file(settings: Settings, tmp_path: Path) -> None:
    configured = settings.model_copy(update={"worker_heartbeat_file": tmp_path / "hb"})
    assert healthcheck(configured) == 1
    Worker(None, configured).touch_heartbeat()  # type: ignore[arg-type]
    assert healthcheck(configured) == 0
    assert healthcheck(configured, max_age_seconds=-1) == 1


def test_the_loop_stops_on_request(settings: Settings, tmp_path: Path) -> None:
    configured = settings.model_copy(
        update={"worker_heartbeat_file": tmp_path / "hb", "worker_poll_seconds": 30}
    )

    async def work(factory: async_sessionmaker[AsyncSession]) -> None:
        worker = Worker(factory, configured)
        task = asyncio.create_task(worker.run())
        await asyncio.sleep(0.5)
        worker.stopping.set()
        # Wakes from its 30 s poll at once.
        await asyncio.wait_for(task, timeout=3)

    run(settings, work)


def test_the_keep_alive_stops_at_the_first_lost_lease(
    settings: Settings, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    configured = settings.model_copy(
        update={"worker_heartbeat_file": tmp_path / "hb", "job_lease_seconds": 0.3}
    )

    async def work(factory: async_sessionmaker[AsyncSession]) -> None:
        await add(factory, "noop")
        async with factory() as db:
            job = await jobs.claim(db, 60)
            assert job is not None
            await jobs.finish(db, job)  # the lease is gone: renew() will say False
            await db.commit()
        # Without the early return this would loop (renewing every 0.1 s)
        # until the timeout; the loop must end by itself instead.
        await asyncio.wait_for(Worker(factory, configured)._keep_alive(job, asyncio.Event()), 3)

    with caplog.at_level("WARNING"):
        run(configured, work)
    assert not [r for r in caplog.records if "no longer leased" in r.getMessage()]
