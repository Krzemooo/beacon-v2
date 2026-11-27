"""A stop request (SIGTERM/SIGINT) that arrives while a job is running.

The contract in worker/main.py: the running job finishes and is marked done,
no further job is claimed, the loop returns, and nothing keeps running.
"""

import asyncio
import os
import signal
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from beacon import plugins
from beacon.config import Settings
from beacon.models import Job
from beacon.worker import jobs
from beacon.worker.main import Worker, _run
from tests.test_jobs import add, row, run, sessions, test_handlers  # noqa: F401  (fixture)

plugins.load()


@pytest.fixture(autouse=True)
def no_periodic_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    # The loop would enqueue the built-in periodic jobs, and they could be
    # claimed instead of the jobs these tests create.
    monkeypatch.setattr("beacon.worker.main.schedule", {})


@pytest.fixture(autouse=True)
def other_tasks_after_each_job(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Count the tasks besides the current one the moment a job has been run.
    Looking later would hide a keep-alive task that is still winding down."""
    counts: list[int] = []
    original = Worker.run_once

    async def counting(self: Worker) -> bool:
        worked = await original(self)
        counts.append(len(asyncio.all_tasks()) - 1)
        return worked

    monkeypatch.setattr(Worker, "run_once", counting)
    return counts


def short_lease(settings: Settings, tmp_path: Path) -> Settings:
    # A lease of 0.3 s makes the keep-alive task renew every 0.1 s, so it is
    # really running while the handler is still busy.
    return settings.model_copy(
        update={
            "worker_heartbeat_file": tmp_path / "hb",
            "job_lease_seconds": 0.3,
            "worker_poll_seconds": 30,
        }
    )


def make_handler(
    stop: Callable[[], None],
) -> Callable[[AsyncSession, dict[str, Any]], Awaitable[None]]:
    async def stop_then_work(db: AsyncSession, payload: dict[str, Any]) -> None:
        stop()
        # The stop request must not cut the job short: keep working across
        # several keep-alive intervals after it.
        await asyncio.sleep(0.5)

    return stop_then_work


async def assert_finished_and_second_untouched(
    factory: async_sessionmaker[AsyncSession], first_id: int, second_id: int
) -> None:
    first: Job = await row(factory, first_id)
    assert first.finished_at is not None
    assert first.failed_at is None
    assert first.last_error is None
    assert first.locked_until is None  # not claimed forever
    assert first.attempts == 1  # ran once, was not retried

    second: Job = await row(factory, second_id)
    assert second.attempts == 0  # the loop did not claim another job
    assert second.finished_at is None
    assert second.locked_until is None


def test_a_stop_request_lets_the_running_job_finish(
    settings: Settings,
    tmp_path: Path,
    test_handlers: Any,  # noqa: F811
    other_tasks_after_each_job: list[int],
) -> None:
    configured = short_lease(settings, tmp_path)
    holder: dict[str, Worker] = {}
    test_handlers("test_stop_inside", make_handler(lambda: holder["w"].stopping.set()))

    async def work(factory: async_sessionmaker[AsyncSession]) -> None:
        first = await add(factory, "test_stop_inside")
        second = await add(factory, "noop")
        assert first is not None and second is not None
        holder["w"] = Worker(factory, configured)
        # Returns by itself: the stop event ends the loop after the job.
        await asyncio.wait_for(holder["w"].run(), timeout=10)

        await assert_finished_and_second_untouched(factory, first, second)

    run(configured, work)
    assert configured.worker_heartbeat_file.exists()
    # The keep-alive task had ended when the job returned.
    assert other_tasks_after_each_job == [0]


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_a_real_signal_lets_the_running_job_finish(
    settings: Settings,
    tmp_path: Path,
    test_handlers: Any,  # noqa: F811
    other_tasks_after_each_job: list[int],
    sig: signal.Signals,
) -> None:
    """The same, through the signal handlers that `_run` installs."""
    configured = short_lease(settings, tmp_path)
    test_handlers("test_signal_inside", make_handler(lambda: os.kill(os.getpid(), sig)))

    async def work(factory: async_sessionmaker[AsyncSession]) -> tuple[int, int, int]:
        first = await add(factory, "test_signal_inside")
        second = await add(factory, "noop")
        assert first is not None and second is not None
        return first, second, await asyncio.wait_for(_run(configured), timeout=10)

    async def go() -> int:
        # `_run` builds its own engine; this one only seeds and inspects.
        async with sessions(configured) as factory:
            first, second, code = await work(factory)
            await assert_finished_and_second_untouched(factory, first, second)
            return code

    assert asyncio.run(go()) == 0  # a clean exit
    assert configured.worker_heartbeat_file.exists()
    assert other_tasks_after_each_job == [0]


def test_a_loop_told_to_stop_before_it_starts_claims_nothing(
    settings: Settings, tmp_path: Path
) -> None:
    """With the stop already requested the loop must not start a job at all:
    the queue is left as it was."""
    configured = short_lease(settings, tmp_path)

    async def work(factory: async_sessionmaker[AsyncSession]) -> None:
        job_id = await add(factory, "noop")
        assert job_id is not None
        worker = Worker(factory, configured)
        worker.stopping.set()
        await asyncio.wait_for(worker.run(), timeout=5)
        job = await row(factory, job_id)
        assert (job.attempts, job.locked_until, job.finished_at) == (0, None, None)
        async with factory() as db:
            claimed = await jobs.claim(db, 60)
            await db.commit()
        assert claimed is not None  # still claimable by the next worker

    run(configured, work)
