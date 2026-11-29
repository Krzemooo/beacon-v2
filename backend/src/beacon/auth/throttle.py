"""Locking out a client after repeated wrong passwords.

In memory and per process: a restart forgives everyone, which is acceptable
for a single-user LAN tool. Keyed by client address. Behind a reverse proxy
that address is the proxy's, unless uvicorn is told to trust the proxy's
``X-Forwarded-For`` (``FORWARDED_ALLOW_IPS``); see ``.env.example``.
"""

from dataclasses import dataclass, field

MAX_FAILURES = 5
LOCKOUT_SECONDS = 15 * 60
# Bounds memory if someone sprays requests from many forged addresses.
TABLE_MAX = 1024


@dataclass
class LoginThrottle:
    # field(default_factory=dict): each instance gets its own dict. A plain
    # `= {}` default would be one dict shared by every instance.
    _failures: dict[str, tuple[int, float]] = field(default_factory=dict)

    def locked_for(self, key: str, now: float) -> float:
        """Seconds until ``key`` may try again; 0 if it may try now."""
        count, last = self._failures.get(key, (0, 0.0))
        if count < MAX_FAILURES:
            return 0.0
        return max(0.0, last + LOCKOUT_SECONDS - now)

    def failed(self, key: str, now: float) -> None:
        self._prune(now)
        count, _ = self._failures.get(key, (0, 0.0))
        # The window runs from the latest failure. (Attempts made while locked
        # out are refused before they get here, so hammering does not extend
        # the lockout: that would let anyone keep the owner locked out.)
        self._failures[key] = (count + 1, now)

    def succeeded(self, key: str) -> None:
        self._failures.pop(key, None)

    def _prune(self, now: float) -> None:
        expired = [k for k, (_, last) in self._failures.items() if now - last > LOCKOUT_SECONDS]
        for key in expired:
            del self._failures[key]
        while len(self._failures) >= TABLE_MAX:
            oldest = min(self._failures, key=lambda k: self._failures[k][1])
            del self._failures[oldest]
