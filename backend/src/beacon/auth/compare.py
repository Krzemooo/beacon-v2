"""Constant-time comparison of secrets that arrived over HTTP."""

import hmac


def constant_time_equals(expected: str, given: str) -> bool:
    """Compare a computed value with attacker-supplied text.

    ``hmac.compare_digest`` runs in constant time (the time does not reveal
    how many leading characters matched) but refuses a ``str`` with non-ASCII
    characters by raising ``TypeError``. HTTP headers are decoded as latin-1,
    so a client can always produce one; that must be a refusal, not a 500.
    Every secret we compare is ASCII (hex digests), so a non-ASCII input can
    only be wrong, and saying so early reveals nothing.
    """
    return given.isascii() and hmac.compare_digest(expected, given)
