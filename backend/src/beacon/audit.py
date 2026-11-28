"""The audit log: one append-only row for every write, stamped with its principal.

``record()`` only adds the row to the caller's session; it never commits. The
audit row therefore commits or rolls back together with the change it
describes, so the log can never claim a write that did not happen.
"""

import hashlib
import json
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from beacon.auth.principals import Principal
from beacon.models import AuditEntry

Outcome = Literal["ok", "denied", "error", "refused"]


def digest(payload: Any) -> str | None:
    """SHA-256 of the payload's canonical JSON, or None for no payload.

    Canonical means key order and whitespace do not matter, so the same data
    always gives the same digest. ``default=str`` covers datetimes and the
    like.
    """
    if payload is None:
        return None
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def record(
    db: AsyncSession,
    actor: Principal,
    action: str,
    target: str | None = None,
    payload: Any = None,
    outcome: Outcome = "ok",
    *,
    payload_sha256: str | None = None,
) -> AuditEntry:
    """Add one audit row to ``db``'s transaction (the caller commits).

    ``payload_sha256`` replaces the digest of ``payload`` when the thing
    written is bytes rather than JSON (a KB page: its SHA-256 proves which
    exact bytes were written)."""
    entry = AuditEntry(
        at=datetime.now(UTC),
        actor_kind=actor.kind,
        actor_id=actor.id,
        action=action,
        target=target,
        payload_digest=payload_sha256 or digest(payload),
        outcome=outcome,
    )
    db.add(entry)
    return entry
