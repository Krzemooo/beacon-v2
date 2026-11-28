"""Ledger partitions: per project (created and dropped with the project) and
per day (ahead of time, dropped after the retention)."""

import asyncio
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.config import Settings
from beacon.ledger import partitions
from beacon.models import Project
from tests.board_helpers import fetch, run_db
from tests.conftest import run_migrations
from tests.test_migrations import _schema_drift


def _children(settings: Settings, parent: str) -> set[str]:
    rows = fetch(
        settings,
        "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
        "WHERE i.inhparent = CAST(:parent AS regclass)",
        parent=parent,
    )
    return {row[0] for row in rows}


def _insert_raw(db: AsyncSession, project_id: str, seq: int, table: str = "ledger") -> Any:
    extra = ", expires_at" if table == "ephemeral" else ""
    extra_value = ", now() + interval '1 day'" if table == "ephemeral" else ""
    kind = "status" if table == "ephemeral" else "finding"
    return db.execute(
        text(
            f"INSERT INTO {table} (project_id, seq, id, type, summary, visibility, trust, "
            f"source, actor_kind, recorded_at{extra}) VALUES (:pid, :seq, :id, :type, 'x', "
            f"'shared', 'agent', 'test', 'system', now(){extra_value})"
        ),
        {"pid": project_id, "seq": seq, "id": f"id{seq}", "type": kind},
    )


def test_creating_a_project_creates_its_partitions(
    user_client: TestClient, settings: Settings
) -> None:
    project = user_client.post("/api/projects", json={"slug": "demo", "name": "Demo"}).json()
    number = fetch(
        settings,
        "SELECT partition_no FROM ledger_counters WHERE project_id = :pid",
        pid=project["project_id"],
    )[0][0]
    assert f"ledger_p_{number}" in _children(settings, "ledger")
    assert f"ledger_current_p_{number}" in _children(settings, "ledger_current")


def test_deleting_a_project_drops_them(user_client: TestClient, settings: Settings) -> None:
    project = user_client.post("/api/projects", json={"slug": "demo", "name": "Demo"}).json()
    pid = project["project_id"]

    async def write(db: AsyncSession) -> None:
        await _insert_raw(db, pid, 1)

    run_db(settings, write)
    response = user_client.delete("/api/projects/demo?confirm=demo")
    assert response.status_code == 204, response.text
    assert not any(name.startswith("ledger_p_") for name in _children(settings, "ledger"))
    assert fetch(settings, "SELECT count(*) FROM ledger_counters")[0][0] == 0
    actions = {r["action"] for r in user_client.get("/api/audit").json()}
    assert "ledger.partitions_drop" in actions


@pytest.mark.parametrize(
    "project_id", ["x'); DROP TABLE audit; --", 'a:b"c', "Robert'); --", "$1 %I %L"]
)
def test_hostile_project_ids_are_quoted(settings: Settings, project_id: str) -> None:
    async def go(db: AsyncSession) -> None:
        db.add(
            Project(project_id=project_id, slug="hostile", name="h", created_at=datetime.now(UTC))
        )
        await db.flush()
        await partitions.ensure_project_partitions(db, project_id)
        await _insert_raw(db, project_id, 1)

    run_db(settings, go)
    # The row landed in the project's own partition, and nothing was dropped.
    number = fetch(
        settings, "SELECT partition_no FROM ledger_counters WHERE project_id = :p", p=project_id
    )[0][0]
    rows = fetch(settings, f"SELECT project_id FROM ledger_p_{number}")
    assert [r[0] for r in rows] == [project_id]
    assert fetch(settings, "SELECT to_regclass('audit') IS NOT NULL")[0][0] is True


def test_ensure_is_idempotent_and_concurrent_safe(settings: Settings) -> None:
    async def project(db: AsyncSession) -> None:
        db.add(Project(project_id="p1", slug="demo", name="d", created_at=datetime.now(UTC)))

    run_db(settings, project)

    async def ensure(db: AsyncSession) -> int:
        return await partitions.ensure_project_partitions(db, "p1")

    async def both() -> list[int]:
        from tests.board_helpers import in_db

        return list(await asyncio.gather(in_db(settings, ensure), in_db(settings, ensure)))

    first, second = asyncio.run(both())
    assert first == second
    assert len(fetch(settings, "SELECT * FROM ledger_counters")) == 1


def test_day_partitions_ahead_and_retention(settings: Settings) -> None:
    today = date(2026, 12, 31)
    old = today - timedelta(days=45)

    async def seed(db: AsyncSession) -> None:
        await partitions.ensure_day_partition(db, old)

    run_db(settings, seed)

    async def go(db: AsyncSession) -> partitions.MaintenanceReport:
        return await partitions.maintain(db, today, retention_days=30)

    report = run_db(settings, go)
    days = _children(settings, "ephemeral")
    assert "ephemeral_d_20261231" in days and "ephemeral_d_20270107" in days
    assert partitions.day_partition_name(old) in report.dropped_days
    assert partitions.day_partition_name(old) not in days
    assert (
        fetch(settings, "SELECT to_regclass(:n)", n=partitions.day_partition_name(old))[0][0]
        is None
    )
    # A second run changes nothing.
    again = run_db(settings, go)
    assert again.created_days == [] and again.dropped_days == []


def test_rows_in_the_default_partition_are_moved_out(settings: Settings) -> None:
    # A day far in the future has no partition yet, so its row goes to the
    # default partition, as if the worker had been down.
    day = date(2031, 5, 17)
    at = datetime(2031, 5, 17, 12, tzinfo=UTC)

    async def seed(db: AsyncSession) -> None:
        await db.execute(
            text(
                "INSERT INTO ephemeral (project_id, seq, id, type, summary, visibility, trust, "
                "source, actor_kind, recorded_at, expires_at) VALUES ('p', 1, 'i', 'status', "
                "'x', 'shared', 'agent', 'test', 'system', :at, :at)"
            ),
            {"at": at},
        )

    run_db(settings, seed)

    async def count_default(db: AsyncSession) -> int:
        return await partitions.default_partition_rows(db)

    assert run_db(settings, count_default) == 1

    async def create(db: AsyncSession) -> bool:
        return await partitions.ensure_day_partition(db, day)

    assert run_db(settings, create) is True
    assert run_db(settings, count_default) == 0
    assert fetch(settings, "SELECT count(*) FROM ephemeral_d_20310517")[0][0] == 1
    assert fetch(settings, "SELECT count(*) FROM ephemeral")[0][0] == 1


def test_the_log_tables_are_append_only(user_client: TestClient, settings: Settings) -> None:
    project = user_client.post("/api/projects", json={"slug": "demo", "name": "Demo"}).json()
    pid = project["project_id"]

    async def write(db: AsyncSession) -> None:
        await _insert_raw(db, pid, 1)

    run_db(settings, write)
    for statement in ("UPDATE ledger SET summary = 'y'", "DELETE FROM ledger"):

        async def attempt(db: AsyncSession, sql: str = statement) -> None:
            await db.execute(text(sql))

        with pytest.raises(DBAPIError, match="append-only"):
            run_db(settings, attempt)


def test_no_drift_with_partitions_present(user_client: TestClient, settings: Settings) -> None:
    user_client.post("/api/projects", json={"slug": "demo", "name": "Demo"})
    assert _children(settings, "ledger")
    assert asyncio.run(_schema_drift(settings.database_url)) == []


def test_round_trip_with_partitions_present(user_client: TestClient, settings: Settings) -> None:
    project = user_client.post("/api/projects", json={"slug": "demo", "name": "Demo"}).json()

    async def write(db: AsyncSession) -> None:
        await _insert_raw(db, project["project_id"], 1)
        await _insert_raw(db, project["project_id"], 2, table="ephemeral")

    run_db(settings, write)

    run_migrations(settings.database_url, "0007", downgrade=True)
    left = fetch(
        settings,
        "SELECT relname FROM pg_class WHERE relname LIKE 'ledger%' OR relname LIKE 'ephemeral%'",
    )
    assert left == []
    run_migrations(settings.database_url, "head")
    assert fetch(settings, "SELECT to_regclass('ledger') IS NOT NULL")[0][0] is True
