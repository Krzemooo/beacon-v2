"""The signed login cookie.

Stateless: the cookie carries its own expiry and an HMAC signature, so the
server keeps no session table. Value format: ``<expires>.<nonce>.<signature>``.

The signing key is derived from *both* ``BEACON_SECRET_KEY`` and the password
hash, so changing the password invalidates every existing login for free.
The price of being stateless: a single login cannot be revoked on its own;
changing the secret key or the password logs everyone out.
"""

import hmac
import secrets
from hashlib import sha256

from beacon.auth.compare import constant_time_equals

COOKIE_NAME = "beacon_login"


def signing_key(secret_key: str, password_hash: str) -> bytes:
    return hmac.new(secret_key.encode(), f"login|{password_hash}".encode(), sha256).digest()


def _sign(key: bytes, body: str) -> str:
    return hmac.new(key, body.encode(), sha256).hexdigest()


def issue(key: bytes, expires_at: int) -> str:
    body = f"{expires_at}.{secrets.token_hex(8)}"
    return f"{body}.{_sign(key, body)}"


def is_valid(key: bytes, value: str, now: int) -> bool:
    expires_text, _, rest = value.partition(".")
    nonce, _, signature = rest.partition(".")
    if not (expires_text and nonce and signature):
        return False
    if not constant_time_equals(_sign(key, f"{expires_text}.{nonce}"), signature):
        return False
    try:
        return int(expires_text) > now
    except ValueError:
        return False
