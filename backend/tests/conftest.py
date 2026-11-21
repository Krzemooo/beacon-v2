"""Shared test fixtures.

Tests run against a real Postgres with pgvector in a throwaway container
(testcontainers), not SQLite and not mocks: the production database is
Postgres, and differences between databases are exactly the bugs a fake hides.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from testcontainers.community.postgres import PostgresContainer

from beacon.config import Settings
from beacon.main import create_app

BACKEND_DIR = Path(__file__).resolve().parents[1]
PGVECTOR_IMAGE = "pgvector/pgvector:pg17"


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    """One container for the whole test run, migrated to head."""
    with PostgresContainer(PGVECTOR_IMAGE, driver="asyncpg") as pg:
        url = pg.get_connection_url()
        run_migrations(url, "head")
        yield url


def run_migrations(url: str, target: str, *, downgrade: bool = False) -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    # Keep pytest's log capture: alembic.ini's logging config would replace it.
    cfg.attributes["configure_logger"] = False
    if downgrade:
        command.downgrade(cfg, target)
    else:
        command.upgrade(cfg, target)


@pytest.fixture
def settings(database_url: str) -> Settings:
    return Settings(database_url=database_url)


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    # Using TestClient as a context manager runs the app's lifespan, so the
    # engine is created and disposed exactly as in production.
    with TestClient(create_app(settings)) as c:
        yield c
