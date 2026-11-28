import asyncio

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import CheckConstraint, text
from sqlalchemy.exc import DBAPIError

import beacon.models  # noqa: F401  (registers the tables on Base.metadata)
from beacon.db import Base, create_engine
from beacon.partitions import include_name
from tests.conftest import run_migrations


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
