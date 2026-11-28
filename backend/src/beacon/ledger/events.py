"""The ``ledger`` notification kind: what open panels (and, later, the KB
link) hear when a ledger changes.

The payload is ids only, ``{"project_id", "seq", "event"}``: entries are
untrusted text and may be large, so nothing of their content travels; a
listener re-reads what it needs through the API. Like every notification it
is sent on commit, never before.

``event`` is one of the constants below. ``decision_accepted`` is the hook
the KB link (PLAN-007) listens for.
"""

from sqlalchemy.ext.asyncio import AsyncSession

from beacon.realtime.bus import notify

KIND = "ledger"

APPENDED = "appended"
DECISION_ACCEPTED = "decision_accepted"
DECISION_REJECTED = "decision_rejected"
RETRACTED = "retracted"
QUARANTINE = "quarantine"
KB_REF = "kb_ref"
# The ledger.partitions job found rows in ephemeral_default.
DEFAULT_PARTITION_ROWS = "default_partition_rows"


async def announce(db: AsyncSession, project_id: str | None, seq: int | None, event: str) -> None:
    await notify(db, KIND, {"project_id": project_id, "seq": seq, "event": event})
