import asyncio
from datetime import UTC, datetime

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import CheckConstraint, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

import beacon.models  # noqa: F401  (registers the tables on Base.metadata)
from beacon.config import Settings
from beacon.db import Base, create_engine
from beacon.ledger import append
from beacon.partitions import include_name
from tests.ai_helpers import execute
from tests.board_helpers import fetch, run_db
from tests.conftest import run_migrations
from tests.ledger_helpers import make_project


async def _extension_installed(url: str) -> bool:
    engine = create_engine(url)
    try:
        async with engine.connect() as conn:
            result = await conn.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'"))
            return result.scalar() == 1
    finally:
        await engine.dispose()


def test_pgvector_is_enabled_after_upgrade(database_url: str) -> None:
    assert asyncio.run(_extension_installed(database_url))


def test_migrations_round_trip(database_url: str) -> None:
    """Every migration must be reversible: down to nothing, then back up."""
    run_migrations(database_url, "base", downgrade=True)
    assert not asyncio.run(_extension_installed(database_url))

    run_migrations(database_url, "head")
    assert asyncio.run(_extension_installed(database_url))


async def _schema_drift(url: str) -> list[object]:
    engine = create_engine(url)
    try:
        async with engine.connect() as conn:
            return await conn.run_sync(
                lambda sync_conn: compare_metadata(
                    # The same filter migrations/env.py uses: runtime
                    # partitions are data, not schema.
                    MigrationContext.configure(sync_conn, opts={"include_name": include_name}),
                    Base.metadata,
                )
            )
    finally:
        await engine.dispose()


def test_models_match_migrations(database_url: str) -> None:
    """The ORM models and the migrated schema must describe the same tables.

    This is what `alembic revision --autogenerate` would find; an empty diff
    means nobody changed a model without writing its migration.
    """
    assert asyncio.run(_schema_drift(database_url)) == []


async def _try_to_rewrite_audit(url: str) -> list[str]:
    """Insert one audit row, then attempt an UPDATE and a DELETE on it."""
    engine = create_engine(url)
    errors: list[str] = []
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO audit (at, actor_kind, actor_id, action, outcome) "
                    "VALUES (now(), 'system', 'test', 'test.append_only', 'ok')"
                )
            )
        for statement in ("UPDATE audit SET outcome = 'error'", "DELETE FROM audit"):
            try:
                async with engine.begin() as conn:
                    await conn.execute(text(statement))
            except DBAPIError as exc:
                errors.append(str(exc.orig))
        async with engine.begin() as conn:
            # TRUNCATE does not fire row triggers; it is how tests reset the table.
            await conn.execute(text("TRUNCATE audit"))
    finally:
        await engine.dispose()
    return errors


def test_audit_is_append_only(database_url: str) -> None:
    errors = asyncio.run(_try_to_rewrite_audit(database_url))
    assert len(errors) == 2
    assert all("audit is append-only" in e for e in errors)


async def _check_constraint_names(url: str) -> set[tuple[str, str]]:
    engine = create_engine(url)
    try:
        async with engine.connect() as conn:
            result = await conn.execute(
                text(
                    "SELECT conrelid::regclass::text, conname FROM pg_constraint "
                    "WHERE contype = 'c' AND connamespace = current_schema()::regnamespace"
                )
            )
            return {(row[0], row[1]) for row in result}
    finally:
        await engine.dispose()


def test_check_constraint_names_match_models(database_url: str) -> None:
    """Every named CHECK in the models exists in the database under that exact name.

    Alembic autogenerate does not compare CHECK constraints, so a wrongly
    prefixed name (a missing op.f() in a migration) would go unnoticed.
    """
    expected = {
        (table.name, str(constraint.name))
        for table in Base.metadata.tables.values()
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint) and constraint.name is not None
    }
    assert expected
    actual = asyncio.run(_check_constraint_names(database_url))
    assert expected <= actual, f"missing: {expected - actual}"


def test_downgrading_past_the_kb_trust_level_keeps_the_entries(settings: Settings) -> None:
    """Both entry tables are append-only, so the downgrade has to get around
    the trigger to rewrite rows that use the new level."""
    project_id = make_project(settings)

    async def write(db: AsyncSession) -> None:
        for type_ in ("finding", "status"):  # `status` entries live in the other table
            await append.append_system(
                db, project_id, type=type_, summary=f"from the kb: {type_}",
                source="beacon://kb", trust="kb",
            )  # fmt: skip

    run_db(settings, write)
    try:
        run_migrations(settings.database_url, "0011", downgrade=True)
        trusts = fetch(
            settings,
            "SELECT trust FROM ledger UNION ALL SELECT trust FROM ephemeral",
        )
        # Back to what the code before 0012 wrote for entries from the KB.
        assert [row.trust for row in trusts] == ["human", "human"]
    finally:
        run_migrations(settings.database_url, "head")
    # Back at head, the trigger is in place again.
    with pytest.raises(DBAPIError, match="append-only"):
        execute(settings, "UPDATE ledger SET summary = 'x'")


def test_machines_enrolled_before_the_audience_column_read_the_narrow_audience(
    settings: Settings,
) -> None:
    """The upgrade must not widen anything: existing machines become `cloud`."""
    run_migrations(settings.database_url, "0012", downgrade=True)
    try:
        execute(
            settings,
            "INSERT INTO machines (machine_id, name, token_hash, enrolled_at) "
            "VALUES ('m1', 'old-box', 'h', now())",
        )
        run_migrations(settings.database_url, "head")
        assert [r.audience for r in fetch(settings, "SELECT audience FROM machines")] == ["cloud"]
    finally:
        run_migrations(settings.database_url, "head")


def test_entries_that_came_back_from_the_kb_are_relabelled(settings: Settings) -> None:
    """Rows written before the `kb` trust level carry `human`; the upgrade
    relabels exactly the ones that came from the KB."""
    project_id = make_project(settings)
    run_migrations(settings.database_url, "0014", downgrade=True)
    try:

        async def write(db: AsyncSession) -> None:
            await append.append_system(
                db,
                project_id,
                type="finding",
                summary="from the kb",
                source="beacon://kb",
                trust="human",
            )
            await append.append_system(
                db,
                project_id,
                type="finding",
                summary="from the panel",
                source="beacon://panel",
                trust="human",
            )

        run_db(settings, write)
        run_migrations(settings.database_url, "head")
        rows = fetch(settings, "SELECT summary, trust FROM ledger ORDER BY seq")
        assert [(r.summary, r.trust) for r in rows] == [
            ("from the kb", "kb"),
            ("from the panel", "human"),
        ]
    finally:
        run_migrations(settings.database_url, "head")


def test_machines_enrolled_before_the_agent_column_are_not_enabled(settings: Settings) -> None:
    """The upgrade must not let Beacon act on a machine nobody opted in."""
    run_migrations(settings.database_url, "0015", downgrade=True)
    try:
        execute(
            settings,
            "INSERT INTO machines (machine_id, name, token_hash, enrolled_at) "
            "VALUES ('m1', 'old-box', 'h', now())",
        )

        run_migrations(settings.database_url, "head")

        rows = fetch(settings, "SELECT agent_enabled FROM machines")
        assert [r.agent_enabled for r in rows] == [False]
    finally:
        run_migrations(settings.database_url, "head")


def test_projects_created_before_the_threshold_column_use_the_default(
    settings: Settings,
) -> None:
    """Upgrading changes nothing for existing projects: NULL means the
    server default."""
    run_migrations(settings.database_url, "0016", downgrade=True)
    try:
        execute(
            settings,
            "INSERT INTO projects (project_id, slug, name, created_at) "
            "VALUES ('p1', 'demo', 'Demo', now())",
        )

        run_migrations(settings.database_url, "head")

        rows = fetch(settings, "SELECT stale_after_seconds FROM projects")
        assert [r.stale_after_seconds for r in rows] == [None]
    finally:
        run_migrations(settings.database_url, "head")


def _minute(minute: int) -> datetime:
    return datetime(2026, 11, 30, 12, minute, tzinfo=UTC)


def _old_session(session_id: str) -> str:
    return (
        "INSERT INTO sessions (session_id, machine, tool, status, first_seen_at, "
        f"last_event_at, last_event_received_at) VALUES ('{session_id}', 'mac-mini', "
        "'claude-code', 'idle', now(), now(), now())"
    )


RECEIVED_EARLY = "'2026-11-30 12:05:01+00'"
RECEIVED_LATE = "'2026-11-30 12:05:02+00'"
RECEIVED_AT_TEN = "'2026-11-30 12:10:00+00'"
MONTH_AHEAD = "'2026-12-30 12:00:00+00'"


def _old_event(
    event_id: str,
    session_id: str,
    hook: str,
    message: str | None,
    minute: int,
    *,
    at: str | None = None,
    received: str = "now()",
) -> str:
    """``at`` and ``received`` are SQL timestamps; ``at`` replaces the minute."""
    quoted = "NULL" if message is None else f"'{message}'"
    event_at = at if at is not None else f"'2026-11-30 12:{minute:02d}:00+00'"
    return (
        "INSERT INTO events (event_id, session_id, machine, tool, hook_event_name, status, "
        f"message, event_at, received_at) VALUES ('{event_id}', '{session_id}', 'mac-mini', "
        f"'claude-code', '{hook}', 'idle', {quoted}, {event_at}, {received})"
    )


def test_sessions_that_already_have_events_get_their_last_turn_backfilled(
    settings: Settings,
) -> None:
    """Per session: the newest prompt or final answer with words in it."""
    run_migrations(settings.database_url, "0017", downgrade=True)
    try:
        for session_id in ("answered", "tool-last", "blank-stop", "tools-only", "tie", "skewed"):
            execute(settings, _old_session(session_id))
        for statement in (
            _old_event("a1", "answered", "UserPromptSubmit", "fix it", 1),
            _old_event("a2", "answered", "Stop", "fixed", 2),
            _old_event("t1", "tool-last", "UserPromptSubmit", "run tests", 1),
            _old_event("t2", "tool-last", "PreToolUse", "Bash: pytest", 2),
            _old_event("b1", "blank-stop", "UserPromptSubmit", "hello", 1),
            _old_event("b2", "blank-stop", "Stop", " \n", 2),
            _old_event("b3", "blank-stop", "Stop", None, 3),
            _old_event("o1", "tools-only", "PreToolUse", "Bash: ls", 1),
            _old_event("o2", "tools-only", "SessionStart", "started", 2),
            # Same timestamp: the one received last wins (as at ingest), not
            # the greater event_id.
            _old_event("e-b", "tie", "UserPromptSubmit", "first", 5, received=RECEIVED_EARLY),
            _old_event("e-a", "tie", "Stop", "second", 5, received=RECEIVED_LATE),
            # A clock a month ahead is clamped to five minutes past receipt
            # (12:15), as at ingest, so the later real prompt (12:20) wins.
            _old_event(
                "s1", "skewed", "Stop", "ahead", 0, at=MONTH_AHEAD, received=RECEIVED_AT_TEN
            ),
            _old_event("s2", "skewed", "UserPromptSubmit", "on time", 20, received="now()"),
        ):
            execute(settings, statement)

        run_migrations(settings.database_url, "head")

        rows = fetch(
            settings,
            "SELECT session_id, last_turn_kind, last_turn_message, last_turn_at "
            "FROM sessions ORDER BY session_id",
        )
        assert [tuple(row) for row in rows] == [
            ("answered", "finished", "fixed", _minute(2)),
            ("blank-stop", "prompt", "hello", _minute(1)),
            ("skewed", "prompt", "on time", _minute(20)),
            ("tie", "finished", "second", _minute(5)),
            ("tool-last", "prompt", "run tests", _minute(1)),
            ("tools-only", None, None, None),
        ]
        # Alone, the clock running ahead is stored clamped, never as reported.
        execute(settings, "DELETE FROM events WHERE event_id = 's2'")
        run_migrations(settings.database_url, "0017", downgrade=True)
        run_migrations(settings.database_url, "head")
        [skewed] = fetch(settings, "SELECT last_turn_at FROM sessions WHERE session_id = 'skewed'")
        assert skewed.last_turn_at == _minute(15)
    finally:
        run_migrations(settings.database_url, "head")


def test_downgrading_past_the_last_turn_drops_its_columns(settings: Settings) -> None:
    try:
        run_migrations(settings.database_url, "0017", downgrade=True)
        columns = fetch(
            settings,
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'sessions' AND column_name LIKE 'last_turn%'",
        )
        constraints = fetch(
            settings,
            "SELECT conname FROM pg_constraint WHERE conname = 'ck_sessions_last_turn_kind'",
        )
        assert columns == []
        assert constraints == []
    finally:
        run_migrations(settings.database_url, "head")


def test_the_last_turn_kind_is_a_closed_set(settings: Settings) -> None:
    with pytest.raises(DBAPIError, match="last_turn_kind"):
        execute(
            settings,
            "INSERT INTO sessions (session_id, machine, tool, status, first_seen_at, "
            "last_event_at, last_event_received_at, last_turn_kind) VALUES ('s', 'm', 't', "
            "'idle', now(), now(), now(), 'thinking')",
        )
