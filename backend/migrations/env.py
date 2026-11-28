"""Alembic environment: how migrations connect to the database.

The URL comes from Beacon's own settings (``BEACON_DATABASE_URL``), so the
app and its migrations can never point at different databases. A caller may
override it with ``config.set_main_option("sqlalchemy.url", ...)`` — the test
suite does this to aim migrations at its throwaway container.
"""

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

import beacon.models  # noqa: F401  (imported for its side effect: registers the tables)
from beacon.config import get_settings
from beacon.db import Base
from beacon.partitions import include_name

config = context.config

if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name)

# Autogenerate (`alembic revision --autogenerate`) compares this metadata with
# the live database. A model's table is only in it once its module has been
# imported, hence `import beacon.models` above.
target_metadata = Base.metadata


def database_url() -> str:
    return config.get_main_option("sqlalchemy.url") or get_settings().database_url


def run_migrations_offline() -> None:
    """Emit SQL to stdout instead of running it (`alembic upgrade head --sql`)."""
    context.configure(
        url=database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_name=include_name,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    # include_name: runtime partitions (one per project, one per day) are
    # data, not schema; autogenerate must not offer to drop them.
    context.configure(
        connection=connection, target_metadata=target_metadata, include_name=include_name
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    # NullPool: a migration run is one short-lived process; no pool needed.
    engine = create_async_engine(database_url(), poolclass=pool.NullPool)
    async with engine.connect() as connection:
        # Alembic's API is synchronous; run_sync bridges it onto the async
        # connection.
        await connection.run_sync(do_run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_async_migrations())
