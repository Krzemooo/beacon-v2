"""The worker's housekeeping jobs. They delete rows, so a wrong cutoff loses
data silently: test both sides of the line with backdated rows."""

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.config import Settings
from beacon.worker import builtin, jobs
from tests.ai_helpers import execute
from tests.board_helpers import fetch, run_db
from tests.conftest import post_event


def test_prune_jobs_removes_only_old_finished_and_failed_jobs(settings: Settings) -> None:
    async def seed(db: AsyncSession) -> None:
        for kind in ("old-done", "old-failed", "new-done", "new-failed", "waiting"):
            await jobs.enqueue(db, kind)

    run_db(settings, seed)
    execute(
        settings,
        "UPDATE jobs SET finished_at = now() - interval '8 days' WHERE kind = 'old-done'",
    )
    execute(
        settings,
        "UPDATE jobs SET failed_at = now() - interval '8 days' WHERE kind = 'old-failed'",
    )
    execute(
        settings, "UPDATE jobs SET finished_at = now() - interval '1 day' WHERE kind = 'new-done'"
    )
    execute(
        settings, "UPDATE jobs SET failed_at = now() - interval '1 day' WHERE kind = 'new-failed'"
    )

    run_db(settings, lambda db: builtin.prune_jobs(db, {}))

    kept = {row.kind for row in fetch(settings, "SELECT kind FROM jobs")}
    assert kept == {"new-done", "new-failed", "waiting"}  # unfinished work is never pruned


def test_prune_hook_outputs_removes_only_old_answers(
    client: TestClient, settings: Settings
) -> None:
    old = post_event(client, event_id="old-event")
    new = post_event(client, event_id="new-event", session_id="session-2")
    for event, age in ((old, "8 days"), (new, "1 day")):
        execute(
            settings,
            "INSERT INTO hook_outputs (event_id, body, created_at) "
            f"VALUES ('{event['event_id']}', NULL, now() - interval '{age}')",
        )

    run_db(settings, lambda db: builtin.prune_hook_outputs(db, {}))

    assert [row.event_id for row in fetch(settings, "SELECT event_id FROM hook_outputs")] == [
        "new-event"
    ]
