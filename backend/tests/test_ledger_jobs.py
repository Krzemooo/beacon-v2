"""The ledger's worker jobs: partition maintenance and checkpoints."""

import asyncio
from datetime import UTC, date, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.auth.principals import OWNER
from beacon.config import Settings
from beacon.ledger import jobs, partitions
from beacon.models import Project
from beacon.worker import main as worker_main
from tests.board_helpers import fetch, run_db
from tests.ledger_helpers import add, agent, make_project


def test_payload_now() -> None:
    assert jobs.payload_now({"now": "2026-12-31"}) == datetime(2026, 12, 31, 12, tzinfo=UTC)
    assert jobs.payload_now({"now": "2026-12-31T23:30:00+00:00"}).hour == 23
    assert jobs.payload_now({}).tzinfo is not None


def test_run_once_with_a_chosen_date(settings: Settings) -> None:
    old = date(2026, 12, 31) - timedelta(days=40)

    async def seed(db: AsyncSession) -> None:
        await partitions.ensure_day_partition(db, old)

    run_db(settings, seed)
    code = asyncio.run(worker_main._run_once(settings, "ledger.partitions", None, "2026-12-31"))
    assert code == 0
    names = {
        r[0]
        for r in fetch(
            settings,
            "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
            "WHERE i.inhparent = 'ephemeral'::regclass",
        )
    }
    assert {"ephemeral_d_20261231", "ephemeral_d_20270107"} <= names
    assert partitions.day_partition_name(old) not in names
    assert fetch(settings, "SELECT to_regclass(:n)", n=partitions.day_partition_name(old)) == [
        (None,)
    ]
    assert asyncio.run(worker_main._run_once(settings, "nope", None, None)) == 2


def test_the_health_endpoint_reports_stranded_rows(user_client: TestClient) -> None:
    health = user_client.get("/api/ledger/health").json()
    assert health == {"pending_reviews": 0, "default_partition_rows": 0}


def _checkpoint(settings: Settings, pid: str, now: datetime, every: int = 200) -> str | None:
    async def go(db: AsyncSession) -> str | None:
        project = await db.get_one(Project, pid)
        result = await jobs.checkpoint_project(db, project, now, every)
        return result.entry.body[0]["text"] if result else None

    return run_db(settings, go)


def test_checkpoints(settings: Settings) -> None:
    pid = make_project(settings)
    session = agent(settings, pid)
    add(settings, session, pid, type="question", summary="Who owns the cron job?")
    add(settings, session, pid, type="decision", subject="db/pool", summary="Pool size 8")
    add(
        settings,
        OWNER,
        pid,
        type="convention",
        subject="style/commits",
        status="accepted",
        summary="English commit messages",
    )
    add(settings, session, pid, summary="secret thing", visibility="lan-only")
    now = datetime.now(UTC)

    assert _checkpoint(settings, pid, now) is None  # few entries, all recent
    later = now + timedelta(days=2)
    body = _checkpoint(settings, pid, later)
    assert body is not None
    assert body.startswith("Ledger checkpoint through seq 4.")
    assert "style/commits: English commit messages" in body
    assert "Who owns the cron job?" in body and "db/pool: Pool size 8" in body
    assert "secret thing" not in body  # rendered for the most restrictive reader
    row = fetch(
        settings,
        "SELECT seq, covers_until_seq, trust, source FROM ledger WHERE type = 'checkpoint'",
    )[0]
    assert (row.seq, row.covers_until_seq, row.trust, row.source) == (
        5,
        4,
        "system",
        jobs.CHECKPOINT_SOURCE,
    )
    # Nothing changed since: no second checkpoint, even a day later.
    assert _checkpoint(settings, pid, later + timedelta(days=1)) is None

    # Enough new entries trigger one at once.
    for _ in range(3):
        add(settings, session, pid)
    again = _checkpoint(settings, pid, later, every=3)
    assert again is not None and again.startswith("Ledger checkpoint through seq 8.")
    # Deterministic: the same view renders the same body.
    assert again.split("\n", 1)[1] == body.split("\n", 1)[1]
