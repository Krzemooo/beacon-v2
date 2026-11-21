"""Database engine and the declarative base for ORM models."""

from sqlalchemy import MetaData, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

# Deterministic constraint names. Without this, Postgres invents names like
# "sessions_machine_id_fkey" and Alembic cannot reliably drop or alter them
# later. See https://alembic.sqlalchemy.org/en/latest/naming.html
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Parent class of every ORM model. Alembic reads ``Base.metadata``."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def create_engine(database_url: str) -> AsyncEngine:
    # pool_pre_ping: test a pooled connection before handing it out, so a
    # database restart shows up as one reconnect instead of a failed request.
    return create_async_engine(database_url, pool_pre_ping=True)


async def ping(engine: AsyncEngine) -> bool:
    """True if the database answers ``SELECT 1``.

    No timeout parameter on purpose: the caller wraps the call in
    ``asyncio.timeout(...)``, the idiomatic way to bound any awaitable.
    """
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        # Timeout, refused connection, bad password: all mean "not healthy".
        # A health check reports failure; it must never raise.
        return False
    return True


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    # expire_on_commit=False: after a commit, objects keep their loaded values
    # instead of being refreshed lazily. Lazy refresh would need a database
    # round trip, which async SQLAlchemy cannot do implicitly.
    return async_sessionmaker(engine, expire_on_commit=False)
