"""The one wall-clock helper. Tests patch ``utcnow`` at the module that calls it."""

from datetime import UTC, datetime


def utcnow() -> datetime:
    """Current time as a timezone-aware UTC datetime."""
    return datetime.now(UTC)
