"""Application settings, read from environment variables.

Every setting is an env var prefixed with ``BEACON_`` (``database_url`` is read
from ``BEACON_DATABASE_URL``). pydantic-settings parses and validates them once,
so the rest of the code receives typed values instead of raw strings.
"""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BEACON_", env_file=".env", extra="ignore")

    # SQLAlchemy URL. The "+asyncpg" part selects the async driver; Alembic
    # uses the same URL, so there is exactly one place to configure the DB.
    database_url: str = "postgresql+asyncpg://beacon:beacon@localhost:5432/beacon"

    # How long /api/health waits for the database before reporting it down.
    db_health_timeout_seconds: float = 2.0

    # Directory with the built web panel (frontend/dist). Unset in local
    # development, where Vite serves the panel itself and proxies /api here.
    static_dir: Path | None = None

    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    """The process-wide settings, built on first use.

    Cached so the environment is parsed once. Tests do not use this: they
    build their own ``Settings(...)`` and pass it to ``create_app``.
    """
    return Settings()
