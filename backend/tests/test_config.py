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


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("https://beacon.example.com", "https://beacon.example.com"),
        ("https://beacon.example.com/", "https://beacon.example.com"),
        (" http://192.0.2.7:8000 ", "http://192.0.2.7:8000"),
        ("", None),
    ],
)
def test_public_url_is_normalised(given: str, stored: str | None) -> None:
    assert Settings(public_url=given).public_url == stored


@pytest.mark.parametrize(
    "bad", ["beacon.example.com", "ftp://beacon.example.com", "https://", "http://["]
)
def test_a_public_url_that_cannot_work_is_refused_at_start(bad: str) -> None:
    # Unvalidated, it silently disabled the cross-origin allowance behind a proxy.
    with pytest.raises(ValidationError, match="public_url"):
        Settings(public_url=bad)
