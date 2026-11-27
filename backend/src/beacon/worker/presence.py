"""Whether a worker is alive, as the app can see it (``worker_seen_at``)."""

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.models import WorkerHeartbeat


async def record_seen(db: AsyncSession) -> None:
    """Note that a worker is alive right now (the caller commits)."""
    # An "upsert": insert the single row, or update it if it already exists.
    statement = insert(WorkerHeartbeat).values(id=1, seen_at=func.now())
    await db.execute(
        statement.on_conflict_do_update(
            index_elements=[WorkerHeartbeat.id], set_={"seen_at": func.now()}
        )
    )
