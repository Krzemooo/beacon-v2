"""Session-bound HMAC ingest tokens, byte-compatible with Beacon v1's reporter.

A reporter that holds the deployment's ingest secret mints a fresh token for
every hook it reports. The token names one machine and one session and
expires after a few minutes, so a token copied out of a hook's environment is
worth very little.

Format: ``v1.<payload>.<signature>``

* ``payload``: base64url without padding of ``"{machine}|{session_id}|{exp}"``,
  ``exp`` being a unix timestamp in seconds;
* ``signature``: hex HMAC-SHA256 of the *encoded* payload, keyed by the
  ingest secret.

Why HMAC and not ``sha256(payload + secret)``: SHA-256 alone is open to a
length-extension attack (anyone holding one valid pair can forge a longer
message); HMAC's nested construction is not. Signatures are compared with
``constant_time_equals`` (``hmac.compare_digest``) so the comparison time
does not reveal how many leading characters of a guess were right.

The reporter (``reporter/beacon_reporter.py``) carries its own stdlib copy of
``mint_token``; ``tests/test_hmac_tokens.py`` pins the two together.
"""

import base64
import binascii
import hmac
from dataclasses import dataclass
from hashlib import sha256

from beacon.auth.compare import constant_time_equals

TOKEN_PREFIX = "v1."
_SEPARATOR = "|"


class IngestTokenError(Exception):
    """Why a token was refused. The message becomes the 401's ``detail``.

    Each failure has its own message so a misconfigured machine can be fixed
    from the response alone. None of them echo the secret or a signature.
    """


# frozen=True: instances are immutable (and hashable), which suits a value
# that only ever describes what a verified token said.
@dataclass(frozen=True)
class IngestClaims:
    machine: str
    session_id: str
    expires_at: int  # unix seconds


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(text: str) -> bytes:
    # Padding was stripped when minting; put it back. `-len % 4` is the
    # number of '=' needed to reach a multiple of four.
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(payload: str, secret: str) -> str:
    return hmac.new(secret.encode(), payload.encode(), sha256).hexdigest()


def mint_token(machine: str, session_id: str, expires_at: int, secret: str) -> str:
    for field, value in (("machine", machine), ("session_id", session_id)):
        if _SEPARATOR in value:
            # A separator inside a field would make the payload ambiguous;
            # verify_token refuses to guess, so the token could never be used.
            raise ValueError(f"{field} must not contain {_SEPARATOR!r}")
    raw = f"{machine}{_SEPARATOR}{session_id}{_SEPARATOR}{int(expires_at)}"
    payload = _b64url_encode(raw.encode())
    return f"{TOKEN_PREFIX}{payload}.{_sign(payload, secret)}"


def looks_like_ingest_token(token: str) -> bool:
    """Which verifier a credential is for. Says nothing about validity."""
    return token.startswith(TOKEN_PREFIX)


def verify_token(token: str, secret: str, now: int) -> IngestClaims:
    """Check structure, signature and expiry, and return what the token says.

    The caller must still compare the claims with the event (``check_binding``).
    """
    if not secret:
        raise IngestTokenError("HMAC ingest tokens are not enabled on this server")

    parts = token.split(".")
    if len(parts) != 3 or parts[0] != TOKEN_PREFIX.rstrip(".") or not parts[1] or not parts[2]:
        raise IngestTokenError("malformed ingest token")
    _, payload, signature = parts

    # Signature first: every later, more specific error is then only ever
    # seen by someone who already holds the secret.
    if not constant_time_equals(_sign(payload, secret), signature):
        raise IngestTokenError("bad ingest token signature")

    try:
        fields = _b64url_decode(payload).decode()
    except (binascii.Error, ValueError) as exc:  # UnicodeDecodeError is a ValueError
        raise IngestTokenError("malformed ingest token payload") from exc

    machine, _, rest = fields.partition(_SEPARATOR)
    session_id, _, exp_text = rest.partition(_SEPARATOR)
    if not machine or not session_id or _SEPARATOR in exp_text:
        raise IngestTokenError("malformed ingest token payload")
    try:
        expires_at = int(exp_text)
    except ValueError as exc:
        raise IngestTokenError("malformed ingest token expiry") from exc

    if expires_at <= now:
        raise IngestTokenError("ingest token expired")
    return IngestClaims(machine=machine, session_id=session_id, expires_at=expires_at)


def check_binding(claims: IngestClaims, machine: str, session_id: str) -> None:
    """A valid token is still only good for the exact session it names."""
    if claims.machine != machine:
        raise IngestTokenError("ingest token machine does not match the event")
    if claims.session_id != session_id:
        raise IngestTokenError("ingest token session_id does not match the event")
