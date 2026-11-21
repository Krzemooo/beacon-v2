import asyncio

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import text

import beacon.models  # noqa: F401  (registers the tables on Base.metadata)
from beacon.db import Base, create_engine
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
                    MigrationContext.configure(sync_conn), Base.metadata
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
