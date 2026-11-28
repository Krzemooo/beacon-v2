"""The ``kb`` notification kind: what open panels hear when the KB link's
state changes (PLAN-004 §2.9, CCR 3 of PLAN-007).

The payload is small and holds no page content:
``{"event", "project_id", "path"}``. A panel re-reads what it shows.
"""

from sqlalchemy.ext.asyncio import AsyncSession

from beacon.realtime.bus import notify

KIND = "kb"

SYNC = "sync"
CONFLICT = "conflict"
WRITTEN = "written"
ADR_CREATED = "adr_created"
ADR_FAILED = "adr_failed"
RESOLVED = "resolved"


async def announce(
    db: AsyncSession, event: str, *, project_id: str | None = None, path: str | None = None
) -> None:
    await notify(db, KIND, {"event": event, "project_id": project_id, "path": path})
