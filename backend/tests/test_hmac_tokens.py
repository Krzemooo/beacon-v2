import pytest

from beacon.ingest.hmac_tokens import (
    IngestTokenError,
    check_binding,
    mint_token,
    verify_token,
)

SECRET = "test-secret"

# Minted by Beacon v1's reporter (`mint_ingest_token("mac-mini", "sess-123",
# "test-secret", now=1_700_000_000)`, TTL 300 s). Machines already wired to v1
# send exactly this format, so v2 must keep producing and accepting it.
V1_REPORTER_TOKEN = (
    "v1.bWFjLW1pbml8c2Vzcy0xMjN8MTcwMDAwMDMwMA"
    ".32c0362e81d9198a23e723751d2ff5346742d9ef6e250f1a360f8c0d1c5aad3e"
)


def test_same_token_as_the_v1_reporter() -> None:
    assert mint_token("mac-mini", "sess-123", 1_700_000_300, SECRET) == V1_REPORTER_TOKEN


def test_v1_reporter_token_verifies() -> None:
    claims = verify_token(V1_REPORTER_TOKEN, SECRET, now=1_700_000_000)
    assert (claims.machine, claims.session_id, claims.expires_at) == (
        "mac-mini",
        "sess-123",
        1_700_000_300,
    )


def test_expired_token_is_refused() -> None:
    with pytest.raises(IngestTokenError, match="expired"):
        verify_token(V1_REPORTER_TOKEN, SECRET, now=1_700_000_300)


def test_wrong_secret_is_refused() -> None:
    with pytest.raises(IngestTokenError, match="signature"):
        verify_token(V1_REPORTER_TOKEN, "another-secret", now=1_700_000_000)


def test_tampered_payload_is_refused() -> None:
    prefix, payload, signature = V1_REPORTER_TOKEN.split(".")
    tampered = f"{prefix}.{payload[:-1]}B.{signature}"
    with pytest.raises(IngestTokenError, match="signature"):
        verify_token(tampered, SECRET, now=1_700_000_000)


@pytest.mark.parametrize("token", ["", "v1.", "v1.a", "v1..sig", "v2.a.b", "a.b.c.d"])
def test_malformed_tokens_are_refused(token: str) -> None:
    with pytest.raises(IngestTokenError):
        verify_token(token, SECRET, now=0)


def test_no_secret_configured_refuses_everything() -> None:
    with pytest.raises(IngestTokenError, match="not enabled"):
        verify_token(V1_REPORTER_TOKEN, "", now=1_700_000_000)


def test_token_is_bound_to_its_machine_and_session() -> None:
    claims = verify_token(V1_REPORTER_TOKEN, SECRET, now=1_700_000_000)
    check_binding(claims, machine="mac-mini", session_id="sess-123")
    with pytest.raises(IngestTokenError, match="machine"):
        check_binding(claims, machine="other", session_id="sess-123")
    with pytest.raises(IngestTokenError, match="session_id"):
        check_binding(claims, machine="mac-mini", session_id="other")


def test_separator_in_a_field_cannot_be_minted() -> None:
    with pytest.raises(ValueError):
        mint_token("mac|mini", "sess", 1, SECRET)


@pytest.mark.parametrize("hostile", ["\xe9", "\u0142", "\x00"])
def test_non_ascii_signature_is_a_refusal_not_a_crash(hostile: str) -> None:
    prefix, payload, _ = V1_REPORTER_TOKEN.split(".")
    with pytest.raises(IngestTokenError, match="signature"):
        verify_token(f"{prefix}.{payload}.{hostile}", SECRET, now=1_700_000_000)
