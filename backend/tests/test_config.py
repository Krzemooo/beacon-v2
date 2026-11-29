import pytest
from pydantic import ValidationError

from beacon.config import Settings


def test_a_status_entry_cannot_outlive_its_partition() -> None:
    # Day partitions are dropped after the retention period; an entry still
    # visible by its TTL would vanish with them.
    with pytest.raises(ValidationError, match="RETENTION"):
        Settings(ledger_status_ttl_days=40, ledger_ephemeral_retention_days=30)


def test_ttl_equal_to_retention_is_fine() -> None:
    settings = Settings(ledger_status_ttl_days=30, ledger_ephemeral_retention_days=30)
    assert settings.ledger_status_ttl_days == 30


@pytest.mark.parametrize(
    ("given", "stored"), [("debug", "DEBUG"), ("INFO", "INFO"), (" warning ", "WARNING")]
)
def test_log_level_is_case_insensitive(given: str, stored: str) -> None:
    assert Settings(log_level=given).log_level == stored


def test_an_unknown_log_level_is_refused_at_start() -> None:
    # logging.basicConfig(level="LOUD") would fail on the first request instead.
    with pytest.raises(ValidationError, match="log_level"):
        Settings(log_level="LOUD")
