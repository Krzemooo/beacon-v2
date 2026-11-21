"""Hashing and checking the panel password with scrypt.

scrypt is a deliberately slow, memory-hard key-derivation function: each
guess costs an attacker real CPU time *and* memory, which is what makes it
suitable for passwords (a plain SHA-256 costs nanoseconds per guess).

Stored format, one self-describing string::

    scrypt:<n>:<r>:<p>:<salt, base64>:<hash, base64>

Keeping the parameters inside the string means they can be raised later
without breaking hashes made with the old ones. Colons, not the more usual
``$``: the hash lives in ``.env``, and Docker Compose and shells both treat
``$`` as the start of a variable, which would silently mangle it.

Run ``beacon-hash-password`` (or ``python -m beacon.auth.passwords``) to make
a hash for ``BEACON_PANEL_PASSWORD_HASH``.
"""

import base64
import getpass
import hashlib
import hmac
import secrets
import sys

N = 2**15  # CPU/memory cost
R = 8  # block size
P = 1  # parallelism
SALT_BYTES = 16
HASH_BYTES = 32
# scrypt needs about 128 * N * R bytes (32 MiB here). OpenSSL's default cap is
# exactly 32 MiB, and the bookkeeping on top of that pushes it over: without an
# explicit, larger maxmem, hashlib raises "memory limit exceeded". Beacon v1
# shipped that bug.
MAXMEM = 64 * 1024 * 1024


def _derive(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        password.encode(), salt=salt, n=n, r=r, p=p, maxmem=MAXMEM, dklen=HASH_BYTES
    )


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(SALT_BYTES)
    digest = _derive(password, salt, N, R, P)
    b64 = base64.b64encode
    return f"scrypt:{N}:{R}:{P}:{b64(salt).decode()}:{b64(digest).decode()}"


def verify_password(password: str, encoded: str) -> bool:
    """True if ``password`` matches ``encoded``. A malformed hash is a mismatch."""
    try:
        scheme, n, r, p, salt_b64, digest_b64 = encoded.split(":")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64, validate=True)
        expected = base64.b64decode(digest_b64, validate=True)
        actual = _derive(password, salt, int(n), int(r), int(p))
    except ValueError:
        # Wrong field count, bad base64 or bad numbers. binascii.Error, which
        # b64decode raises, is a subclass of ValueError.
        return False
    return hmac.compare_digest(actual, expected)


def main() -> None:
    """Prompt for a password twice and print its hash."""
    password = getpass.getpass("Panel password: ")
    if len(password) < 8:
        sys.exit("Use at least 8 characters.")
    if getpass.getpass("Repeat: ") != password:
        sys.exit("The passwords do not match.")
    print(hash_password(password))


if __name__ == "__main__":
    main()
