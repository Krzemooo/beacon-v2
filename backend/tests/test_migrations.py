import asyncio
import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import ModuleType

import pytest
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import CheckConstraint, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

import beacon.models  # noqa: F401  (registers the tables on Base.metadata)
from beacon.config import Settings
from beacon.db import Base, create_engine
from beacon.domain.directives import DirectiveKind
from beacon.ledger import append
from beacon.partitions import include_name
from tests.ai_helpers import execute
from tests.board_helpers import fetch, run_db
from tests.conftest import BACKEND_DIR, run_migrations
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


# 0022 deletes the sessions that belong to no project, so the sessions the tests
# below carry across it belong to this one.
OLD_PROJECT = (
    "INSERT INTO projects (project_id, slug, name, created_at) "
    "VALUES ('p-old', 'old', 'Old', now())"
)


def _old_session(session_id: str) -> str:
    return (
        "INSERT INTO sessions (session_id, machine, tool, status, first_seen_at, "
        "last_event_at, last_event_received_at, project_id) VALUES "
        f"('{session_id}', 'mac-mini', 'claude-code', 'idle', now(), now(), now(), 'p-old')"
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


# The upgrade's expected result for _insert_old_turns, by session_id.
BACKFILLED = [
    ("answered", "finished", "fixed", _minute(2)),
    ("blank-stop", "prompt", "hello", _minute(1)),
    ("skewed", "prompt", "on time", _minute(20)),
    ("tie", "finished", "second", _minute(5)),
    ("tool-last", "prompt", "run tests", _minute(1)),
    ("tools-only", None, None, None),
    ("waiting", "prompt", "deploy it", _minute(3)),
]


def _insert_old_turns(settings: Settings) -> None:
    """Sessions and events as they were before 0018, one case per session."""
    execute(settings, OLD_PROJECT)
    for session_id, *_ in BACKFILLED:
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
        _old_event("s1", "skewed", "Stop", "ahead", 0, at=MONTH_AHEAD, received=RECEIVED_AT_TEN),
        _old_event("s2", "skewed", "UserPromptSubmit", "on time", 20, received="now()"),
        _old_event("w1", "waiting", "UserPromptSubmit", "deploy it", 3),
    ):
        execute(settings, statement)


def _last_turns(settings: Settings) -> list[tuple[object, ...]]:
    rows = fetch(
        settings,
        "SELECT session_id, last_turn_kind, last_turn_message, last_turn_at "
        "FROM sessions ORDER BY session_id",
    )
    return [tuple(row) for row in rows]


@pytest.fixture
def last_turn_migration(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """The 0018 migration module that the next ``run_migrations`` executes.

    Alembic loads every migration file afresh for each command, so patching a
    loaded module changes nothing unless the command reuses that load: every
    command in the test gets this one ``ScriptDirectory``.
    """
    script = ScriptDirectory.from_config(Config(str(BACKEND_DIR / "alembic.ini")))
    monkeypatch.setattr(ScriptDirectory, "from_config", lambda config: script)
    migration = script.get_revision("0018")
    assert migration is not None
    return migration.module


def test_sessions_that_already_have_events_get_their_last_turn_backfilled(
    settings: Settings,
) -> None:
    """Per session: the newest prompt or final answer with words in it."""
    run_migrations(settings.database_url, "0017", downgrade=True)
    try:
        _insert_old_turns(settings)

        run_migrations(settings.database_url, "head")

        assert _last_turns(settings) == BACKFILLED
        # Alone, the clock running ahead is stored clamped, never as reported.
        execute(settings, "DELETE FROM events WHERE event_id = 's2'")
        run_migrations(settings.database_url, "0017", downgrade=True)
        run_migrations(settings.database_url, "head")
        [skewed] = fetch(settings, "SELECT last_turn_at FROM sessions WHERE session_id = 'skewed'")
        assert skewed.last_turn_at == _minute(15)
    finally:
        run_migrations(settings.database_url, "head")


def test_a_backfill_in_many_small_batches_picks_the_same_turns(
    settings: Settings, last_turn_migration: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seven sessions in batches of two: three full batches and a partial one."""
    monkeypatch.setattr(last_turn_migration, "BATCH_SIZE", 2)
    run_migrations(settings.database_url, "0017", downgrade=True)
    try:
        _insert_old_turns(settings)

        run_migrations(settings.database_url, "head")

        assert _last_turns(settings) == BACKFILLED
    finally:
        run_migrations(settings.database_url, "head")


@dataclass(frozen=True)
class _OldEvent:
    event_id: str
    session_id: str
    hook: str
    message: str | None
    at: datetime
    received: datetime


def _random_old_events(rng: random.Random, sessions: int) -> list[_OldEvent]:
    """Few distinct minutes, so equal times and equal receipts are common; a
    clock a month ahead on some events; blank and missing messages."""
    start = datetime(2026, 11, 30, 12, tzinfo=UTC)
    hooks = ["UserPromptSubmit", "Stop", "PreToolUse", "SessionStart"]
    messages = [None, "", " \n", "fix it", "done", "Bash: ls"]
    events = []
    for s in range(sessions):
        for _ in range(rng.randint(0, 10)):
            received = start + timedelta(minutes=rng.randint(0, 4))
            behind = timedelta(minutes=rng.randint(0, 3))
            ahead = rng.random() < 0.2
            at = received + timedelta(days=30) if ahead else received - behind
            events.append(
                _OldEvent(
                    event_id=f"e{len(events):04d}",
                    session_id=f"s{s:02d}",
                    hook=rng.choice(hooks),
                    message=rng.choice(messages),
                    at=at,
                    received=received,
                )
            )
    return events


def _newest_turns(session_ids: list[str], events: list[_OldEvent]) -> list[tuple[object, ...]]:
    """The expected backfill, computed in Python instead of SQL."""
    expected: list[tuple[object, ...]] = []
    for session_id in session_ids:
        turns = [
            e
            for e in events
            if e.session_id == session_id
            and e.hook in ("UserPromptSubmit", "Stop")
            and e.message
            and e.message.strip()
        ]
        if not turns:
            expected.append((session_id, None, None, None))
            continue

        def turn_at(e: _OldEvent) -> datetime:
            return min(e.at, e.received + timedelta(minutes=5))

        newest = max(turns, key=lambda e: (turn_at(e), e.received, e.event_id))
        kind = "prompt" if newest.hook == "UserPromptSubmit" else "finished"
        expected.append((session_id, kind, newest.message, turn_at(newest)))
    return expected


def test_a_batched_backfill_of_generated_history_matches_an_independent_oracle(
    settings: Settings, last_turn_migration: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Forty sessions in batches of three: thirteen full batches and a partial one."""
    monkeypatch.setattr(last_turn_migration, "BATCH_SIZE", 3)
    session_ids = [f"s{s:02d}" for s in range(40)]
    events = _random_old_events(random.Random(18), len(session_ids))
    run_migrations(settings.database_url, "0017", downgrade=True)
    try:
        execute(settings, OLD_PROJECT)
        execute(
            settings,
            "INSERT INTO sessions (session_id, machine, tool, status, first_seen_at, "
            "last_event_at, last_event_received_at, project_id) SELECT s, 'mac-mini', "
            "'claude-code', 'idle', now(), now(), now(), 'p-old' "
            "FROM unnest(CAST(:ids AS text[])) AS s",
            ids=session_ids,
        )
        execute(
            settings,
            "INSERT INTO events (event_id, session_id, machine, tool, hook_event_name, status, "
            "message, event_at, received_at) SELECT e, s, 'mac-mini', 'claude-code', h, 'idle', "
            "m, a, r FROM unnest(CAST(:e AS text[]), CAST(:s AS text[]), CAST(:h AS text[]), "
            "CAST(:m AS text[]), CAST(:a AS timestamptz[]), CAST(:r AS timestamptz[])) "
            "AS t(e, s, h, m, a, r)",
            e=[e.event_id for e in events],
            s=[e.session_id for e in events],
            h=[e.hook for e in events],
            m=[e.message for e in events],
            a=[e.at for e in events],
            r=[e.received for e in events],
        )

        run_migrations(settings.database_url, "head")

        assert _last_turns(settings) == _newest_turns(session_ids, events)
    finally:
        run_migrations(settings.database_url, "head")


class Interrupted(Exception):
    """Stands in for whatever stops a migration half-way (a crash, a kill)."""


# A turn the live ingest records for 'tie' while the backfill runs.
LIVE_TURN = (
    "UPDATE sessions SET last_turn_kind = 'prompt', last_turn_message = 'live', "
    "last_turn_at = :at WHERE session_id = 'tie'"
)
WITH_LIVE_TURN = [
    ("tie", "prompt", "live", _minute(30)) if row[0] == "tie" else row for row in BACKFILLED
]


def test_a_backfill_interrupted_after_one_batch_resumes_on_the_next_run(
    settings: Settings, last_turn_migration: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(last_turn_migration, "BATCH_SIZE", 2)
    run_migrations(settings.database_url, "0017", downgrade=True)
    try:
        _insert_old_turns(settings)
        backfill_batch = last_turn_migration._backfill_batch
        batches_done: list[list[str]] = []

        def one_batch_then_crash(bind: Connection, session_ids: list[str]) -> None:
            if batches_done:
                raise Interrupted
            backfill_batch(bind, session_ids)
            batches_done.append(session_ids)

        with monkeypatch.context() as patch, pytest.raises(Interrupted):
            patch.setattr(last_turn_migration, "_backfill_batch", one_batch_then_crash)
            run_migrations(settings.database_url, "head")

        # The schema step and the first batch are committed, 0018 is not
        # stamped yet, so the next start runs the whole migration again.
        [version] = fetch(settings, "SELECT version_num FROM alembic_version")
        assert version.version_num == "0017"
        assert _last_turns(settings) == [
            *BACKFILLED[:2],
            *[(session_id, None, None, None) for session_id, *_ in BACKFILLED[2:]],
        ]
        # Meanwhile a live ingest records a newer turn for a session the
        # backfill has not reached: the next run must not overwrite it.
        execute(settings, LIVE_TURN, at=_minute(30))

        # Up to 0018 only: the stamp below is this migration's, whatever the head is.
        run_migrations(settings.database_url, "0018")

        assert _last_turns(settings) == WITH_LIVE_TURN
        [version] = fetch(settings, "SELECT version_num FROM alembic_version")
        assert version.version_num == "0018"
        columns = fetch(
            settings,
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'sessions' AND column_name LIKE 'last_turn%' ORDER BY 1",
        )
        assert [c.column_name for c in columns] == [
            "last_turn_at",
            "last_turn_kind",
            "last_turn_message",
        ]
        constraints = fetch(
            settings,
            "SELECT conname FROM pg_constraint WHERE conname = 'ck_sessions_last_turn_kind'",
        )
        assert len(constraints) == 1
    finally:
        run_migrations(settings.database_url, "head")


def test_a_turn_written_while_its_batch_runs_is_not_overwritten(
    settings: Settings, last_turn_migration: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ingest may record a turn between a batch's choice of sessions and
    its UPDATE; the backfilled turn is older and must not replace it."""
    monkeypatch.setattr(last_turn_migration, "BATCH_SIZE", 2)
    backfill_batch = last_turn_migration._backfill_batch

    def ingest_then_backfill(bind: Connection, session_ids: list[str]) -> None:
        if "tie" in session_ids:
            # The migration's own connection is in autocommit mode, so this
            # write is committed before the batch starts, as a live one would be.
            bind.execute(text(LIVE_TURN), {"at": _minute(30)})
        backfill_batch(bind, session_ids)

    monkeypatch.setattr(last_turn_migration, "_backfill_batch", ingest_then_backfill)
    run_migrations(settings.database_url, "0017", downgrade=True)
    try:
        _insert_old_turns(settings)

        run_migrations(settings.database_url, "head")

        assert _last_turns(settings) == WITH_LIVE_TURN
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


def _directive(settings: Settings, directive_id: str, kind: str) -> None:
    execute(
        settings,
        "INSERT INTO directives (directive_id, session_id, kind, payload, created_at, "
        "created_by_kind, created_by_id, expires_at) VALUES (:id, 's', :kind, '{}', now(), "
        "'human', 'owner', now() + interval '1 hour')",
        id=directive_id,
        kind=kind,
    )


def _old_session_for_directives(settings: Settings) -> None:
    execute(settings, OLD_PROJECT)
    execute(
        settings,
        "INSERT INTO sessions (session_id, machine, tool, status, first_seen_at, "
        "last_event_at, last_event_received_at, project_id) VALUES ('s', 'm', 'claude-code', "
        "'idle', now(), now(), now(), 'p-old')",
    )


def test_every_directive_kind_passes_the_database_check(settings: Settings) -> None:
    _old_session_for_directives(settings)

    for kind in DirectiveKind:
        _directive(settings, f"d-{kind.value}", kind.value)

    rows = fetch(settings, "SELECT kind FROM directives ORDER BY kind")
    assert [r.kind for r in rows] == sorted(k.value for k in DirectiveKind)


def test_downgrading_past_operator_messages_deletes_only_them(settings: Settings) -> None:
    _old_session_for_directives(settings)
    _directive(settings, "reply", "operator_message")
    _directive(settings, "withdrawal", "withdraw_task")
    try:
        run_migrations(settings.database_url, "0018", downgrade=True)

        rows = fetch(settings, "SELECT directive_id FROM directives")
        assert [r.directive_id for r in rows] == ["withdrawal"]
        with pytest.raises(DBAPIError, match="ck_directives_kind"):
            _directive(settings, "reply-again", "operator_message")
    finally:
        run_migrations(settings.database_url, "head")
    # Back at head, a reply can be stored again.
    _directive(settings, "reply-at-head", "operator_message")


# --- 0022: only sessions that belong to a project are kept ----------------------


def _unlinked_session(
    settings: Settings, session_id: str, remote: str | None, cwd: str, first: int, last: int
) -> None:
    execute(
        settings,
        "INSERT INTO sessions (session_id, machine, tool, status, cwd, git_remote, first_seen_at, "
        "last_event_at, last_event_received_at) VALUES (:id, 'mac-mini', 'claude-code', 'idle', "
        ":cwd, :remote, :first, :last, :last)",
        id=session_id,
        cwd=cwd,
        remote=remote,
        first=_minute(first),
        last=_minute(last),
    )


def _task(settings: Settings, task_id: str, status: str, session_id: str, *, live: bool) -> None:
    execute(
        settings,
        "INSERT INTO tasks (task_id, title, brief, status, created_at, updated_at, "
        "created_by_kind, created_by_id) VALUES (:id, 't', 'b', :status, now(), now(), "
        "'human', 'owner')",
        id=task_id,
        status=status,
    )
    execute(
        settings,
        "INSERT INTO assignments (assignment_id, task_id, session_id, machine, claimed_at, "
        "released_at, outcome) VALUES (:a, :id, :session, 'mac-mini', now(), "
        "CASE WHEN :live THEN NULL ELSE now() END, CASE WHEN :live THEN NULL ELSE 'review' END)",
        a=f"a-{task_id}",
        id=task_id,
        session=session_id,
        live=live,
    )


def _window(settings: Settings, source_id: str, session_id: str | None, kind: str) -> None:
    execute(
        settings,
        "INSERT INTO embeddings (source_kind, source_id, chunk_no, session_id, content, "
        "content_sha256, source_at, created_at) VALUES (:kind, :id, 0, :session, :id, :id, "
        "now(), now())",
        kind=kind,
        id=source_id,
        session=session_id,
    )


def _column(settings: Settings, sql: str) -> list[object]:
    return [row[0] for row in fetch(settings, sql)]


def test_sessions_of_no_project_are_purged_and_their_repos_remembered(settings: Settings) -> None:
    run_migrations(settings.database_url, "0021", downgrade=True)
    try:
        execute(settings, OLD_PROJECT)
        execute(settings, _old_session("kept"))  # belongs to a project
        # Two sessions of one repo, one of another, one with no repo at all.
        _unlinked_session(settings, "a", "github.com/ex/gone", "/work/a", 1, 5)
        _unlinked_session(settings, "b", "github.com/ex/gone", "/work/b", 3, 9)
        _unlinked_session(settings, "c", "github.com/ex/other", "/work/c", 2, 2)
        _unlinked_session(settings, "bare", None, "/work/bare", 4, 4)
        for event_id, session_id in [
            ("e-kept", "kept"),
            ("e-a1", "a"),
            ("e-a2", "a"),
            ("e-b", "b"),
        ]:
            execute(settings, _old_event(event_id, session_id, "Stop", "done", 1))
        execute(settings, _old_event("e-c", "c", "Stop", "done", 1))
        # The board: a task held by an unlinked session goes back in the queue (its
        # assignment is deleted with the session, and a held task with no lease
        # would be stuck); one held by a kept session, and finished work, stay.
        _task(settings, "held", "in_progress", "a", live=True)
        _task(settings, "finished", "review", "a", live=False)
        _task(settings, "mine", "in_progress", "kept", live=True)
        for directive_id, session_id in [("d-a", "a"), ("d-kept", "kept")]:
            execute(
                settings,
                "INSERT INTO directives (directive_id, session_id, kind, payload, created_at, "
                "created_by_kind, created_by_id, expires_at) VALUES (:id, :session, "
                "'operator_message', '{}', now(), 'human', 'owner', now() + interval '1 hour')",
                id=directive_id,
                session=session_id,
            )
        # Derived data of the deleted events is deleted too, the rest stays.
        _window(settings, "e-a1", "a", "transcript_window")
        _window(settings, "e-kept", "kept", "transcript_window")
        _window(settings, "task-result", None, "task_result")

        run_migrations(settings.database_url, "head")

        assert _column(settings, "SELECT session_id FROM sessions") == ["kept"]
        assert _column(settings, "SELECT event_id FROM events") == ["e-kept"]
        assert dict(fetch(settings, "SELECT task_id, status FROM tasks")) == {
            "held": "queued",
            "finished": "review",
            "mine": "in_progress",
        }
        assert _column(settings, "SELECT assignment_id FROM assignments") == ["a-mine"]
        assert _column(settings, "SELECT directive_id FROM directives") == ["d-kept"]
        assert sorted(_column(settings, "SELECT source_id FROM embeddings")) == [
            "e-kept",
            "task-result",
        ]
        remotes = fetch(settings, "SELECT * FROM seen_remotes ORDER BY remote_url_normalized")
        assert [
            (r.remote_url_normalized, r.first_seen_at, r.last_seen_at, r.event_count, r.example_cwd)
            for r in remotes
        ] == [
            ("github.com/ex/gone", _minute(1), _minute(9), 3, "/work/b"),
            ("github.com/ex/other", _minute(2), _minute(2), 1, "/work/c"),
        ]
    finally:
        run_migrations(settings.database_url, "head")
