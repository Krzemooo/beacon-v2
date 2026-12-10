"""A project's retrieval memory (the ``embeddings`` chunks), for the panel.

Two questions: which chunks the memory holds and why search would skip any of
them (``chunks``, ``chunk``), and what the chat's ``search_history`` finds for
a query (``search_memory``, the same ``retrieval.search.search`` call). How
much is kept in all is ``retrieval/inventory.py``.

"Why search would skip it" is computed from the predicates search itself
filters with (``retrieval/exclusions.py``), so the badge and the search agree.
Chunk text is untrusted (written by agents and sessions): it is returned as a
plain string for the panel to show as text, never to a model.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Literal, get_args

from sqlalchemy import text
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.ai.client import AiClient
from beacon.config import Settings
from beacon.ledger.queries import visibilities
from beacon.retrieval import search
from beacon.retrieval.exclusions import (
    KB_PAGE_SHARED,
    LEDGER_OF_CHUNK,
    LEDGER_QUARANTINED,
    LEDGER_RETRACTED,
    LEDGER_VISIBLE,
    Excluded,
)

# The kinds of chunk, as ``models.EMBED_SOURCE_KINDS`` (a test keeps the two equal).
MemoryKind = Literal["transcript_window", "task_result", "chat_summary", "ledger_entry", "kb_page"]
MEMORY_KINDS: Final[tuple[str, ...]] = get_args(MemoryKind)
# The dataclasses keep a kind as the str the database returns; the API models
# narrow it to MemoryKind.
# What a chunk was cut from, as the panel links to it.
SourceKind = Literal["session", "task", "ledger", "kb_page"]

# Chunks per page of the memory browser.
PAGE_SIZE: Final = 50
# The start of a chunk's text shown in the list.
PREVIEW_CHARS: Final = 300
# A chunk's text (or a search hit's) is cut here.
MAX_CONTENT_CHARS: Final = 8_000


@dataclass(frozen=True, slots=True)
class Source:
    kind: SourceKind
    ref: str


@dataclass(frozen=True, slots=True)
class ChunkSummary:
    id: int
    kind: str
    source_id: str
    chunk_no: int
    session_id: str | None
    visibility: str | None
    source_at: datetime
    embedded: bool
    preview: str
    excluded: list[Excluded]


@dataclass(frozen=True, slots=True)
class ChunkPage:
    chunks: list[ChunkSummary]
    # Pass as ``before`` for the next page; None on the last one.
    next_before: int | None


@dataclass(frozen=True, slots=True)
class ChunkDetail:
    id: int
    kind: str
    source_id: str
    chunk_no: int
    session_id: str | None
    visibility: str | None
    source_at: datetime
    embedded: bool
    excluded: list[Excluded]
    content: str
    truncated: bool
    source: Source | None


@dataclass(frozen=True, slots=True)
class MemoryHit:
    id: int
    kind: str
    source_id: str
    session_id: str | None
    source_at: datetime
    score: float
    content: str
    truncated: bool


@dataclass(frozen=True, slots=True)
class MemorySearch:
    mode: str
    note: str | None
    hits: list[MemoryHit]


# --- the chunks ---------------------------------------------------------------------

# The reasons search would skip a chunk, as flags over ``CHUNK_FROM``: the
# ledger's own two (``LEDGER_RETRACTED``, ``LEDGER_QUARANTINED``) and these.
# ``l`` is NULL for a chunk that is not a ledger entry, so the ledger flags are
# false for it; a ledger chunk whose entry is missing reads as "audience",
# which search skips too. No flag is ever NULL, so ``NOT`` of them is exact.
_AUDIENCE: Final = f"(e.source_kind = 'ledger_entry' AND NOT coalesce({LEDGER_VISIBLE}, false))"
_NOT_SHARED: Final = f"(e.source_kind = 'kb_page' AND NOT {KB_PAGE_SHARED})"
# Search skips the chunk for at least one reason: the list's ``skipped``
# filter and the inventory's count, built from the same flags as the badges.
CHUNK_SKIPPED: Final = (
    f"({LEDGER_RETRACTED} OR {LEDGER_QUARANTINED} OR {_AUDIENCE} OR {_NOT_SHARED})"
)

# The columns both the list and the detail show, with the flags.
_CHUNK_COLUMNS = f"""
    e.id, e.source_kind, e.source_id, e.chunk_no, e.session_id, e.visibility, e.source_at,
    e.embedding IS NOT NULL AS embedded,
    {LEDGER_RETRACTED} AS retracted,
    {LEDGER_QUARANTINED} AS quarantined,
    {_AUDIENCE} AS audience,
    {_NOT_SHARED} AS not_shared
"""
# The flags read ``l`` and ``:vis`` (``visibilities`` of the chat's audience).
CHUNK_FROM: Final = f"""
    FROM embeddings e
    LEFT JOIN ledger l ON e.source_kind = 'ledger_entry' AND {LEDGER_OF_CHUNK}
"""


def _excluded(row: Row[Any]) -> list[Excluded]:
    flags: list[tuple[Excluded, bool]] = [
        ("retracted", row.retracted),
        ("quarantined", row.quarantined),
        ("audience", row.audience),
        ("not_shared", row.not_shared),
    ]
    return [reason for reason, applies in flags if applies]


async def chunks(
    db: AsyncSession,
    settings: Settings,
    project_id: str,
    *,
    kinds: Sequence[MemoryKind] | None = None,
    before: int | None = None,
    skipped: bool | None = None,
    embedded: bool | None = None,
    since: datetime | None = None,
) -> ChunkPage:
    """The project's chunks, newest (highest id) first, ``PAGE_SIZE`` at a time.
    Keyset paging: ``before`` is the last id of the previous page. Each filter
    left as None keeps every chunk; the others are combined with AND:
    ``kinds`` (any of them), ``skipped`` (search would skip the chunk, or
    would find it), ``embedded`` (has its embedding, or waits for the worker),
    ``since`` (``source_at`` at or after it)."""
    # Only fixed SQL text is joined here; every value is a bound parameter.
    where = ["e.project_id = :pid"]
    params: dict[str, Any] = {
        "pid": project_id,
        "vis": visibilities(settings.ai_ledger_audience),
        "preview": PREVIEW_CHARS,
        "limit": PAGE_SIZE + 1,
    }
    if kinds is not None:
        where.append("e.source_kind = ANY(:kinds)")
        params["kinds"] = list(kinds)
    if before is not None:
        where.append("e.id < :before")
        params["before"] = before
    if skipped is not None:
        where.append(CHUNK_SKIPPED if skipped else f"NOT {CHUNK_SKIPPED}")
    if embedded is not None:
        where.append("e.embedding IS NOT NULL" if embedded else "e.embedding IS NULL")
    if since is not None:
        where.append("e.source_at >= :since")
        params["since"] = since
    sql = f"""
        SELECT {_CHUNK_COLUMNS}, left(e.content, :preview) AS preview
        {CHUNK_FROM}
        WHERE {" AND ".join(where)}
        ORDER BY e.id DESC
        LIMIT :limit
    """
    # One row more than a page tells whether there is a next page.
    rows = (await db.execute(text(sql), params)).all()
    page = [_summary(row) for row in rows[:PAGE_SIZE]]
    next_before = page[-1].id if len(rows) > PAGE_SIZE else None
    return ChunkPage(chunks=page, next_before=next_before)


def _summary(row: Row[Any]) -> ChunkSummary:
    return ChunkSummary(
        id=row.id,
        kind=row.source_kind,
        source_id=row.source_id,
        chunk_no=row.chunk_no,
        session_id=row.session_id,
        visibility=row.visibility,
        source_at=row.source_at,
        embedded=row.embedded,
        preview=row.preview,
        excluded=_excluded(row),
    )


async def chunk(
    db: AsyncSession, settings: Settings, project_id: str, chunk_id: int
) -> ChunkDetail | None:
    """One chunk of the project with its text, or None when the project has no
    such chunk (another project's chunk is not confirmed to exist)."""
    sql = f"""
        SELECT {_CHUNK_COLUMNS},
               left(e.content, :max) AS content, length(e.content) > :max AS truncated
        {CHUNK_FROM}
        WHERE e.project_id = :pid AND e.id = :id
    """
    row = (
        await db.execute(
            text(sql),
            {
                "pid": project_id,
                "id": chunk_id,
                "vis": visibilities(settings.ai_ledger_audience),
                "max": MAX_CONTENT_CHARS,
            },
        )
    ).one_or_none()
    if row is None:
        return None
    return ChunkDetail(
        id=row.id,
        kind=row.source_kind,
        source_id=row.source_id,
        chunk_no=row.chunk_no,
        session_id=row.session_id,
        visibility=row.visibility,
        source_at=row.source_at,
        embedded=row.embedded,
        excluded=_excluded(row),
        content=row.content,
        truncated=row.truncated,
        source=_source(row.source_kind, row.source_id, row.session_id),
    )


def _source(kind: str, source_id: str, session_id: str | None) -> Source | None:
    """What the chunk was cut from, as the panel can open it. A transcript
    window's ``source_id`` is an event, so it points at its session instead."""
    match kind:
        case "transcript_window":
            return Source("session", session_id) if session_id is not None else None
        case "task_result":
            return Source("task", source_id)
        case "ledger_entry":
            return Source("ledger", source_id)
        case "kb_page":
            return Source("kb_page", source_id)
        case _:
            # A chat summary belongs to a conversation, which no project page shows.
            return None


# --- the search tester --------------------------------------------------------------


async def search_memory(
    db: AsyncSession,
    ai: AiClient,
    settings: Settings,
    project_id: str,
    query: str,
    kinds: list[MemoryKind] | None,
) -> MemorySearch:
    """What ``search_history`` finds for ``query`` in the project: the very
    same call, with the chat's ledger audience. Without an embedding model it
    runs on full text and says so."""
    kind_names: list[str] | None = list(kinds) if kinds is not None else None
    found = await search.search(db, ai, settings, query, project_id=project_id, kinds=kind_names)
    return MemorySearch(
        mode=found.mode,
        note=found.note,
        hits=[
            MemoryHit(
                id=hit.id,
                kind=hit.source_kind,
                source_id=hit.source_id,
                session_id=hit.session_id,
                source_at=hit.source_at,
                score=hit.score,
                content=hit.content[:MAX_CONTENT_CHARS],
                truncated=len(hit.content) > MAX_CONTENT_CHARS,
            )
            for hit in found.hits
        ],
    )
