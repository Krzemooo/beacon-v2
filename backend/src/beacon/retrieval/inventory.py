"""How much Beacon keeps for a project, counted for the panel's Knowledge tab.

One query per count, each narrowed to the project: sessions through
``ix_sessions_project_id``, the ledger through its own partition (the table is
LIST-partitioned by project), KB pages through ``ix_kb_pages_project_kind`` and
chunks through ``ix_embeddings_project_kind``. Tasks have no index by project;
a board holds few of them. Events are not counted: the sessions' newest
activity says more, at a fraction of the cost.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.config import Settings
from beacon.models import AgentSession, Embedding, KbPage, LedgerEntry, LedgerRetracted, Task
from beacon.retrieval.enqueue import embed_on
from beacon.retrieval.memory_view import MEMORY_KINDS


@dataclass(frozen=True, slots=True)
class SessionCount:
    total: int
    # Beacon's receive time of the newest event (not a reporter's clock).
    last_seen_at: datetime | None


@dataclass(frozen=True, slots=True)
class TaskCount:
    by_status: dict[str, int]


@dataclass(frozen=True, slots=True)
class LedgerCount:
    by_visibility: dict[str, int]
    retracted: int


@dataclass(frozen=True, slots=True)
class KbPageCount:
    shared: int
    not_shared: int


@dataclass(frozen=True, slots=True)
class MemoryCount:
    kind: str
    total: int
    embedded: int
    # Chunks waiting for the worker to embed them.
    pending: int
    newest_at: datetime | None


@dataclass(frozen=True, slots=True)
class Inventory:
    embedding_enabled: bool
    sessions: SessionCount
    tasks: TaskCount
    ledger: LedgerCount
    kb_pages: KbPageCount
    memory: list[MemoryCount]
    # Chunks of no project (chat summaries): counted, never listed.
    memory_without_project: int


async def inventory(db: AsyncSession, settings: Settings, project_id: str) -> Inventory:
    """Counts of what Beacon keeps for the project."""
    return Inventory(
        embedding_enabled=embed_on(settings),
        sessions=await _sessions(db, project_id),
        tasks=await _tasks(db, project_id),
        ledger=await _ledger(db, project_id),
        kb_pages=await _kb_pages(db, project_id),
        memory=await _memory(db, project_id),
        memory_without_project=await db.scalar(
            select(func.count()).select_from(Embedding).where(Embedding.project_id.is_(None))
        )
        or 0,
    )


async def _sessions(db: AsyncSession, project_id: str) -> SessionCount:
    total, last_seen_at = (
        await db.execute(
            select(func.count(), func.max(AgentSession.last_event_received_at)).where(
                AgentSession.project_id == project_id
            )
        )
    ).one()
    return SessionCount(total=total, last_seen_at=last_seen_at)


async def _tasks(db: AsyncSession, project_id: str) -> TaskCount:
    rows = await db.execute(
        select(Task.status, func.count()).where(Task.project_id == project_id).group_by(Task.status)
    )
    return TaskCount(by_status={str(status): n for status, n in rows})


async def _ledger(db: AsyncSession, project_id: str) -> LedgerCount:
    rows = await db.execute(
        select(LedgerEntry.visibility, func.count())
        .where(LedgerEntry.project_id == project_id)
        .group_by(LedgerEntry.visibility)
    )
    retracted = await db.scalar(
        select(func.count())
        .select_from(LedgerRetracted)
        .where(LedgerRetracted.project_id == project_id)
    )
    return LedgerCount(
        by_visibility={visibility: n for visibility, n in rows}, retracted=retracted or 0
    )


async def _kb_pages(db: AsyncSession, project_id: str) -> KbPageCount:
    # count(*) FILTER (WHERE ...): both numbers in one pass over the project's pages.
    shared, not_shared = (
        await db.execute(
            select(
                func.count().filter(KbPage.shared_body.is_not(None)),
                func.count().filter(KbPage.shared_body.is_(None)),
            ).where(KbPage.project_id == project_id, KbPage.deleted_at.is_(None))
        )
    ).one()
    return KbPageCount(shared=shared, not_shared=not_shared)


async def _memory(db: AsyncSession, project_id: str) -> list[MemoryCount]:
    # count(col) skips NULLs: the chunks that have their embedding.
    rows = await db.execute(
        select(
            Embedding.source_kind,
            func.count(),
            func.count(Embedding.embedding),
            func.max(Embedding.source_at),
        )
        .where(Embedding.project_id == project_id)
        .group_by(Embedding.source_kind)
    )
    counts = [
        MemoryCount(
            kind=kind,
            total=total,
            embedded=embedded,
            pending=total - embedded,
            newest_at=newest_at,
        )
        for kind, total, embedded, newest_at in rows
    ]
    return sorted(counts, key=lambda count: MEMORY_KINDS.index(count.kind))
