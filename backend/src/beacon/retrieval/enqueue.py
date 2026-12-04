"""``embed_enqueue``: find new past work and queue its chunks for embedding.

Every 5 minutes (while AI with an embedding model is configured) each
source is scanned past its cursor (``embed_cursors``): events that carry a
transcript, tasks, ledger entries, chat summaries. Their chunks are inserted
with ``embedding`` NULL; ``embed_backlog`` fills the vectors later.

Duplicates cost nothing: ``INSERT ... ON CONFLICT DO NOTHING`` on
``(source_kind, content_sha256)`` skips a chunk whose text is already
stored, which is what happens to the overlapping transcript tails that
successive events of one session send.

The cursor compares with ``>=``, not ``>``: rows with the same timestamp as
the last one seen are scanned again rather than missed, and the SHA makes
the second visit a no-op.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import secret_scan
from beacon.config import Settings, get_settings
from beacon.ledger.queries import visibilities
from beacon.models import EmbedCursor, Embedding
from beacon.retrieval import chunk
from beacon.worker.registry import periodic

SCAN_LIMIT = 1_000
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def embed_on(settings: Settings) -> bool:
    return settings.ai_enabled and settings.ai_embed_model is not None


@dataclass(frozen=True)
class Source:
    kind: str
    source_id: str
    chunks: list[str]
    source_at: datetime
    project_id: str | None = None
    session_id: str | None = None
    visibility: str | None = None
    # The source's text can change (a task gets its result, a summary is
    # rewritten): its old chunks are replaced rather than kept beside.
    replace: bool = False


async def add(db: AsyncSession, source: Source, now: datetime) -> int:
    """Store a source's chunks (the caller commits); returns how many were new.

    A source that looks like it holds a credential is dropped whole, before
    anything is stored or sent to the embedding endpoint (which may be a
    hosted one). The scan sees all the source's chunks joined, not each chunk
    alone: a private key or a ``KEY=`` and its value can be split by a window
    boundary, and the half without the marker would otherwise pass.
    """
    if secret_scan.scan(["\n".join(source.chunks)]) is not None:
        chunks: list[str] = []
    else:
        chunks = source.chunks
    shas = [chunk.sha256(c) for c in chunks]
    if source.replace:
        await db.execute(
            delete(Embedding).where(
                Embedding.source_kind == source.kind,
                Embedding.source_id == source.source_id,
                Embedding.content_sha256.not_in(shas),
            )
        )
    added = 0
    for number, (content, sha) in enumerate(zip(chunks, shas, strict=True)):
        statement = (
            insert(Embedding)
            .values(
                source_kind=source.kind,
                source_id=source.source_id,
                chunk_no=number,
                project_id=source.project_id,
                session_id=source.session_id,
                visibility=source.visibility,
                content=content,
                content_sha256=sha,
                source_at=source.source_at,
                created_at=now,
            )
            .on_conflict_do_nothing(constraint="uq_embeddings_source_kind")
            .returning(Embedding.id)
        )
        if await db.scalar(statement) is not None:
            added += 1
    return added


async def _cursor(db: AsyncSession, kind: str) -> datetime:
    row = await db.get(EmbedCursor, kind)
    return row.last_seen_at if row is not None else EPOCH


async def _advance(db: AsyncSession, kind: str, seen: Sequence[datetime], now: datetime) -> None:
    if not seen:
        return
    last = max(seen)
    statement = (
        insert(EmbedCursor)
        .values(source_kind=kind, last_seen_at=last, updated_at=now)
        .on_conflict_do_update(
            index_elements=[EmbedCursor.source_kind],
            set_={"last_seen_at": last, "updated_at": now},
        )
    )
    await db.execute(statement)


# --- the sources -----------------------------------------------------------------------
# Raw SQL with bound parameters: each is one join that reads clearer as SQL
# than as a chain of ORM calls.


async def transcripts(db: AsyncSession, since: datetime) -> list[Source]:
    rows = await db.execute(
        text(
            "SELECT e.event_id, e.session_id, e.transcript, e.received_at, "
            "s.project_id, p.slug FROM events e "
            "JOIN sessions s ON s.session_id = e.session_id "
            "LEFT JOIN projects p ON p.project_id = s.project_id "
            "WHERE e.transcript IS NOT NULL AND e.received_at >= :since "
            "ORDER BY e.received_at LIMIT :limit"
        ),
        {"since": since, "limit": SCAN_LIMIT},
    )
    out = []
    for r in rows:
        turns: Any = r.transcript
        out.append(
            Source(
                kind="transcript_window",
                source_id=r.event_id,
                chunks=chunk.transcript_windows(r.slug, r.session_id, turns or []),
                source_at=r.received_at,
                project_id=r.project_id,
                session_id=r.session_id,
            )
        )
    return out


async def tasks(db: AsyncSession, since: datetime) -> list[Source]:
    rows = await db.execute(
        text(
            "SELECT t.task_id, t.title, t.brief, t.result, t.status, t.updated_at, "
            "t.project_id, p.slug FROM tasks t "
            "LEFT JOIN projects p ON p.project_id = t.project_id "
            "WHERE t.updated_at >= :since ORDER BY t.updated_at LIMIT :limit"
        ),
        {"since": since, "limit": SCAN_LIMIT},
    )
    return [
        Source(
            kind="task_result",
            source_id=r.task_id,
            chunks=chunk.task_chunks(r.slug, r.title, r.brief, r.result, str(r.status)),
            source_at=r.updated_at,
            project_id=r.project_id,
            replace=True,
        )
        for r in rows
    ]


async def ledger_entries(db: AsyncSession, since: datetime, settings: Settings) -> list[Source]:
    # Only what the chat's audience may read is sent to the embedding model.
    rows = await db.execute(
        text(
            "SELECT l.id, l.project_id, p.slug, l.type, l.subject, l.summary, l.body, "
            "l.visibility, l.session_id, l.recorded_at FROM ledger l "
            "JOIN projects p ON p.project_id = l.project_id "
            "WHERE l.recorded_at >= :since AND l.visibility = ANY(:vis) "
            "ORDER BY l.recorded_at LIMIT :limit"
        ),
        {"since": since, "vis": visibilities(settings.ai_ledger_audience), "limit": SCAN_LIMIT},
    )
    return [
        Source(
            kind="ledger_entry",
            source_id=r.id,
            chunks=chunk.ledger_chunks(r.slug, r.type, r.subject, r.summary, r.body or []),
            source_at=r.recorded_at,
            project_id=r.project_id,
            session_id=r.session_id,
            visibility=r.visibility,
        )
        for r in rows
    ]


async def summaries(db: AsyncSession, since: datetime) -> list[Source]:
    rows = await db.execute(
        text(
            "SELECT conversation_id, title, summary, updated_at FROM conversations "
            "WHERE summary IS NOT NULL AND updated_at >= :since "
            "ORDER BY updated_at LIMIT :limit"
        ),
        {"since": since, "limit": SCAN_LIMIT},
    )
    return [
        Source(
            kind="chat_summary",
            source_id=r.conversation_id,
            chunks=chunk.summary_chunks(r.title, r.summary),
            source_at=r.updated_at,
            replace=True,
        )
        for r in rows
    ]


async def kb_pages(db: AsyncSession, since: datetime) -> list[Source]:
    """Pages whose shared text changed (set, edited or cleared). A cleared
    page yields no chunks, so ``replace`` removes the ones it had."""
    rows = await db.execute(
        text(
            "SELECT k.path, k.title, k.shared_body, k.share_updated_at, k.project_id, p.slug "
            "FROM kb_pages k LEFT JOIN projects p ON p.project_id = k.project_id "
            "WHERE k.share_updated_at >= :since ORDER BY k.share_updated_at LIMIT :limit"
        ),
        {"since": since, "limit": SCAN_LIMIT},
    )
    return [
        Source(
            kind="kb_page",
            source_id=r.path,
            chunks=chunk.kb_chunks(r.slug, r.path, r.title, r.shared_body) if r.shared_body else [],
            source_at=r.share_updated_at,
            project_id=r.project_id,
            # Only pages their owner marked shared get here; the search checks again.
            visibility="shared",
            replace=True,
        )
        for r in rows
    ]


async def scan(db: AsyncSession, settings: Settings, now: datetime | None = None) -> int:
    """One pass over every source; returns how many chunks were queued."""
    now = now or datetime.now(UTC)
    added = 0
    for kind in ("transcript_window", "task_result", "ledger_entry", "chat_summary", "kb_page"):
        since = await _cursor(db, kind)
        if kind == "transcript_window":
            found = await transcripts(db, since)
        elif kind == "task_result":
            found = await tasks(db, since)
        elif kind == "ledger_entry":
            found = await ledger_entries(db, since, settings)
        elif kind == "kb_page":
            found = await kb_pages(db, since)
        else:
            found = await summaries(db, since)
        for source in found:
            added += await add(db, source, now)
        await _advance(db, kind, [s.source_at for s in found], now)
    return added


@periodic("embed_enqueue", every=300, timeout=120, when=embed_on)
async def embed_enqueue(db: AsyncSession, payload: dict[str, Any]) -> None:
    await scan(db, get_settings())
