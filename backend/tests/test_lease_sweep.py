"""The lease sweep (board/sweep.py), with an injected ``now``."""

import asyncio
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.board.sweep import SweepReport, sweep_leases
from beacon.config import Settings
from beacon.domain.status import SessionStatus
from beacon.domain.tasks import TaskStatus
from beacon.worker.registry import handlers, schedule
from tests.board_helpers import (
    add_project,
    add_session,
    assign,
    create,
    fetch,
    in_db,
    now,
    run_db,
    task_row,
)

STALE = timedelta(seconds=900)


def sweep(settings: Settings, at: datetime) -> SweepReport:
    async def go(db: AsyncSession) -> SweepReport:
        return await sweep_leases(db, at, settings=settings)

    return run_db(settings, go)


def outcomes(settings: Settings) -> list[Any]:
    return [r.outcome for r in fetch(settings, "SELECT outcome FROM assignments")]


def _on(settings: Settings) -> Settings:
    return settings.model_copy(update={"directives_enabled": True, "permissions_enabled": True})


def test_it_is_a_registered_periodic_job() -> None:
    assert "lease_sweep" in handlers
    assert schedule["lease_sweep"].every_seconds == 60


def test_a_fresh_claim_on_an_idle_session_waits_for_stale_after(settings: Settings) -> None:
    add_session(settings, status=SessionStatus.IDLE)
    task_id = create(settings)
    assign(settings, task_id)
    start = now()
    assert sweep(settings, start + STALE - timedelta(seconds=5)).released == []
    report = sweep(settings, start + STALE + timedelta(seconds=5))
    assert report.released == [(task_id, "lease_expired", "queued")]
    task = task_row(settings, task_id)
    assert (task.status, task.attempts) == (TaskStatus.QUEUED, 1)
    audit = fetch(settings, "SELECT actor_kind FROM audit WHERE action = 'task.sweep'")
    assert [r.actor_kind for r in audit] == ["system"]


def test_a_working_session_is_never_swept(settings: Settings) -> None:
    add_session(settings)
    task_id = create(settings)
    assign(settings, task_id)
    for hours in range(1, 4):
        later = now() + timedelta(hours=hours)

        async def report_in(db: AsyncSession, at: datetime = later) -> None:
            await db.execute(text("UPDATE sessions SET last_event_received_at = :at"), {"at": at})

        run_db(settings, report_in)
        assert sweep(settings, later + timedelta(minutes=10)).released == []
    assert task_row(settings, task_id).status is TaskStatus.ASSIGNED


def test_an_ended_session_releases_at_once(settings: Settings) -> None:
    add_session(settings)
    task_id = create(settings)
    assign(settings, task_id)

    async def end(db: AsyncSession) -> None:
        await db.execute(text("UPDATE sessions SET status = 'done'"))

    run_db(settings, end)
    assert sweep(settings, now()).released == [(task_id, "session_ended", "queued")]


def test_an_undelivered_brief_refunds_the_attempt(settings: Settings) -> None:
    on = _on(settings)
    add_session(on, status=SessionStatus.IDLE)
    task_id = create(on, permitted_tools=["Bash"])
    assign(on, task_id)
    report = sweep(on, now() + STALE + timedelta(seconds=5))
    assert report.released == [(task_id, "undelivered", "queued")]
    assert task_row(on, task_id).attempts == 0
    # Everything that hung off the lease is gone.
    assert fetch(on, "SELECT count(*) FROM tool_grants WHERE revoked_at IS NULL")[0][0] == 0
    pending = "SELECT count(*) FROM directives WHERE delivered_at IS NULL AND cancelled_at IS NULL"
    assert fetch(on, pending)[0][0] == 0


def test_an_expired_brief_releases_even_a_busy_session(settings: Settings) -> None:
    """A session that keeps reporting but never reaches a hook that can
    carry the brief would otherwise hold the task forever."""
    on = _on(settings)
    add_session(on)
    task_id = create(on)
    assign(on, task_id)

    async def expire(db: AsyncSession) -> None:
        await db.execute(text("UPDATE directives SET expires_at = now() - interval '1 second'"))

    run_db(on, expire)
    assert sweep(on, now()).released == [(task_id, "undelivered", "queued")]


def test_the_last_attempt_fails_the_task(settings: Settings) -> None:
    add_session(settings, status=SessionStatus.IDLE)
    task_id = create(settings, max_attempts=1)
    assign(settings, task_id)
    report = sweep(settings, now() + STALE + timedelta(seconds=5))
    assert report.released == [(task_id, "lease_expired", "failed")]


def test_a_delivered_brief_is_withdrawn_when_the_lease_expires(settings: Settings) -> None:
    on = _on(settings)
    add_session(on, status=SessionStatus.IDLE)
    task_id = create(on)
    assign(on, task_id)

    async def deliver(db: AsyncSession) -> None:
        await db.execute(text("UPDATE assignments SET delivered_at = now()"))
        await db.execute(text("UPDATE directives SET delivered_at = now()"))

    run_db(on, deliver)
    sweep(on, now() + STALE + timedelta(seconds=5))
    assert outcomes(on) == ["lease_expired"]
    kinds = fetch(on, "SELECT kind FROM directives WHERE delivered_at IS NULL")
    assert [r.kind for r in kinds] == ["withdraw_task"]


def test_two_sweepers_in_parallel_release_once(settings: Settings) -> None:
    for n in range(5):
        add_session(settings, f"s{n}", status=SessionStatus.IDLE)
        assign(settings, create(settings, title=f"t{n}"), f"s{n}")
    later = now() + STALE + timedelta(seconds=5)

    async def both() -> list[SweepReport]:
        async def one() -> SweepReport:
            async def go(db: AsyncSession) -> SweepReport:
                return await sweep_leases(db, later, settings=settings)

            return await in_db(settings, go)

        return list(await asyncio.gather(one(), one()))

    reports = asyncio.run(both())
    assert sum(len(r.released) for r in reports) == 5
    assert outcomes(settings) == ["lease_expired"] * 5
    assert len(fetch(settings, "SELECT 1 FROM audit WHERE action = 'task.sweep'")) == 5


@pytest.mark.parametrize(
    "stale_after_seconds",
    [60, 3600],
    ids=["shorter-than-default", "longer-than-default"],
)
def test_the_sweep_uses_the_projects_threshold(
    settings: Settings, stale_after_seconds: int
) -> None:
    """The same threshold as the session's ``stale`` flag (the project's
    own), so the sweep never takes a task from a session the board shows as
    live, and does not wait for the server default either."""
    add_project(settings, stale_after_seconds=stale_after_seconds)
    add_session(settings, status=SessionStatus.IDLE, project_id="p1")
    task_id = create(settings, project_id="p1")
    assign(settings, task_id)
    start = now()
    threshold = timedelta(seconds=stale_after_seconds)

    early = sweep(settings, start + threshold - timedelta(seconds=5))
    due = sweep(settings, start + threshold + timedelta(seconds=5))

    assert early.released == []
    assert due.released == [(task_id, "lease_expired", "queued")]


def test_a_project_without_a_threshold_uses_the_default(settings: Settings) -> None:
    add_project(settings)
    add_session(settings, status=SessionStatus.IDLE, project_id="p1")
    task_id = create(settings, project_id="p1")
    assign(settings, task_id)
    start = now()

    early = sweep(settings, start + STALE - timedelta(seconds=5))
    due = sweep(settings, start + STALE + timedelta(seconds=5))

    assert early.released == []
    assert due.released == [(task_id, "lease_expired", "queued")]
