"""The jobs queue and the worker loop (beacon/worker), on a real Postgres:
SKIP LOCKED and lease expiry are database behaviour a fake would not have."""

import asyncio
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
from beacon.models import Job
from beacon.worker import jobs
from beacon.worker.main import SchemaNotAtHead, Worker, check_schema, healthcheck
from beacon.worker.registry import handler, handlers, schedule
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

    assert run(settings, work) == len(schedule)


@pytest.fixture
def test_handlers() -> Any:
    """Register job kinds for one test, then remove them."""
    added: list[str] = []

    def register(kind: str, fn: Callable[[AsyncSession, dict[str, Any]], Awaitable[None]]) -> None:
        handler(kind)(fn)
        added.append(kind)

    yield register
    for kind in added:
        handlers.pop(kind)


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


def test_health_reports_when_a_worker_was_last_seen(client: TestClient, settings: Settings) -> None:
    assert client.get("/api/health").json()["worker_seen_at"] is None

    async def work(factory: async_sessionmaker[AsyncSession]) -> None:
        await add(factory, "heartbeat")
        await Worker(factory, settings).run_once()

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
