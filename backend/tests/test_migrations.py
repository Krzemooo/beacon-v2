import asyncio

from sqlalchemy import text

from beacon.db import create_engine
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
