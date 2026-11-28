"""State changes of Beacon-owned KB pages (``kb_writes`` rows), each with
its audit row and ``kb`` event.

The KB jobs act as internal principals (PLAN-004 §2.3):
``orchestrator/kb-writer`` writes, ``orchestrator/kb-poller`` notices
human edits between writes.
"""

from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from beacon import audit
from beacon.auth.principals import Principal
from beacon.kb import events
from beacon.models import KbWrite

WRITER = Principal(kind="orchestrator", id="kb-writer")
POLLER = Principal(kind="orchestrator", id="kb-poller")

# Audit actions (PLAN-004 §2.4).
WRITE = "kb.write"
CREATE = "kb.create"
RESOLVE = "kb.resolve"


async def mark_conflict(
    db: AsyncSession, write: KbWrite, reason: str, now: datetime, actor: Principal = WRITER
) -> None:
    """Someone else changed (or removed) a page Beacon owns: stop writing
    it until a human chooses Overwrite or Detach in the panel."""
    write.state = "conflict"
    write.conflict_at = now
    write.last_error = reason
    audit.record(
        db, actor, WRITE, target=write.path, payload={"refused": reason}, outcome="refused"
    )
    await events.announce(db, events.CONFLICT, project_id=write.project_id, path=write.path)
