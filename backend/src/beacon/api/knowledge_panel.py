"""The panel's view of what Beacon keeps for a project (all routes need the login).

Shared KB pages:

* ``GET /projects/{slug}/knowledge``: the shared KB pages Beacon keeps for the
  project and how far their chunks are embedded.
* ``GET /projects/{slug}/knowledge/page?path=``: one page's kept text and chunks.
* ``POST /projects/{slug}/knowledge/preview``: the prompt a delegate would get
  for a task with the given title and brief.

The retrieval memory (every kind of chunk ``search_history`` reads):

* ``GET /projects/{slug}/knowledge/inventory``: counts of sessions, tasks,
  ledger entries, KB pages and chunks.
* ``GET /projects/{slug}/knowledge/memory?kind=&before=&skipped=&embedded=&since=``:
  the chunks, newest first, each with the reasons search would skip it;
  ``kind`` repeats, the filters combine with AND.
* ``GET /projects/{slug}/knowledge/memory/{chunk_id}``: one chunk's text.
* ``POST /projects/{slug}/knowledge/memory/search``: what ``search_history``
  finds for a query in the project.

Only panel users read these: a session asks for passages through
``/knowledge/search`` (``api/knowledge.py``), never for whole pages.
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from beacon import projects
from beacon.ai.client import AiClient
from beacon.api.ai_status import get_ai
from beacon.api.deps import CurrentUser, Db, SettingsDep
from beacon.api.knowledge import MAX_QUERY, NEEDS_EMBEDDINGS, PassageOut
from beacon.board.service import Brief, Title
from beacon.errors import Conflict, NotFound
from beacon.retrieval import inventory as inventory_view
from beacon.retrieval import memory_view, shared_view
from beacon.retrieval.enqueue import embed_on
from beacon.retrieval.exclusions import Excluded
from beacon.retrieval.memory_view import MemoryKind, SourceKind

router = APIRouter(tags=["knowledge"], dependencies=[CurrentUser])

# The app's model client (``app.state.ai``), as the chat uses it.
Ai = Annotated[AiClient, Depends(get_ai)]
# Chunk ids are Postgres bigints: a larger number would fail in the driver (500).
MAX_CHUNK_ID = 2**63 - 1


class SharedPageOut(BaseModel):
    path: str
    title: str | None
    kind: str
    status: str | None
    # Characters of text Beacon keeps.
    chars: int
    # When that text last changed.
    shared_at: datetime | None
    chunks: int
    # Chunks that have their embedding: the rest wait for the worker.
    embedded: int


class KnowledgeOverview(BaseModel):
    embedding_enabled: bool
    pages: list[SharedPageOut]
    # Shared pages in all; ``pages`` is cut at a limit.
    shared_total: int
    # Pages of the project's KB whose text Beacon does not keep.
    not_shared: int


class ChunkOut(BaseModel):
    text: str
    embedded: bool


class PageOut(BaseModel):
    path: str
    title: str | None
    body: str
    chunks: list[ChunkOut]


class PreviewIn(BaseModel):
    title: Title
    brief: Brief


class PreviewOut(BaseModel):
    passages: list[PassageOut]
    # Exactly what a session receives (the brief's fence carries a random id
    # in a real one), cut to ``budget`` characters.
    prompt: str
    budget: int


@router.get("/projects/{slug}/knowledge", response_model=KnowledgeOverview)
async def overview(slug: str, db: Db, settings: SettingsDep) -> KnowledgeOverview:
    project = await projects.get_by_slug(db, slug)
    found = await shared_view.shared_pages(db, project.project_id)
    return KnowledgeOverview(
        embedding_enabled=embed_on(settings),
        pages=[SharedPageOut(**vars(page)) for page in found.pages],
        shared_total=found.total,
        not_shared=found.not_shared,
    )


@router.get("/projects/{slug}/knowledge/page", response_model=PageOut)
async def page(
    slug: str, db: Db, path: Annotated[str, Query(min_length=1, max_length=500)]
) -> PageOut:
    project = await projects.get_by_slug(db, slug)
    found = await shared_view.page_detail(db, project.project_id, path)
    if found is None:
        raise NotFound("no shared page with that path in this project")
    return PageOut(
        path=found.path,
        title=found.title,
        body=found.body,
        chunks=[ChunkOut(text=c.text, embedded=c.embedded) for c in found.chunks],
    )


@router.post("/projects/{slug}/knowledge/preview", response_model=PreviewOut)
async def preview(slug: str, body: PreviewIn, db: Db, settings: SettingsDep) -> PreviewOut:
    """Previewing is a read: it embeds the title and brief like an assignment
    does, and stores nothing."""
    if not embed_on(settings):
        raise Conflict(NEEDS_EMBEDDINGS)
    project = await projects.get_by_slug(db, slug)
    built = await shared_view.preview(db, settings, project.project_id, body.title, body.brief)
    return PreviewOut(
        passages=[PassageOut(path=p.path, text=p.text) for p in built.passages],
        prompt=built.prompt,
        budget=built.budget,
    )


# --- the retrieval memory -----------------------------------------------------------


class _FromService(BaseModel):
    # Built from the service's dataclasses by attribute (``model_validate``).
    model_config = ConfigDict(from_attributes=True)


class SessionsOut(_FromService):
    total: int
    # When Beacon last received an event of one of them.
    last_seen_at: datetime | None


class TasksOut(_FromService):
    by_status: dict[str, int]


class LedgerOut(_FromService):
    by_visibility: dict[str, int]
    retracted: int


class KbPagesOut(_FromService):
    shared: int
    not_shared: int


class MemoryCountOut(_FromService):
    kind: MemoryKind
    total: int
    embedded: int
    # Waiting for the worker to embed them.
    pending: int
    # That search_history skips (the memory list's ``skipped=true``).
    skipped: int
    newest_at: datetime | None


class Inventory(_FromService):
    embedding_enabled: bool
    sessions: SessionsOut
    tasks: TasksOut
    ledger: LedgerOut
    kb_pages: KbPagesOut
    # One row per kind the project has chunks of.
    memory: list[MemoryCountOut]
    # Chunks of no project (chat summaries): counted here, never listed.
    memory_without_project: int


class ChunkSummary(_FromService):
    id: int
    kind: MemoryKind
    source_id: str
    chunk_no: int
    session_id: str | None
    visibility: str | None
    source_at: datetime
    embedded: bool
    # The start of the text (untrusted: show it as plain text).
    preview: str
    # Why search_history would skip the chunk; empty when it can find it.
    excluded: list[Excluded]


class MemoryPage(_FromService):
    chunks: list[ChunkSummary]
    # Pass as ``before`` for the next page; None on the last one.
    next_before: int | None


class SourceOut(_FromService):
    kind: SourceKind
    # A session id, task id, ledger entry id or KB page path.
    ref: str


class ChunkDetail(_FromService):
    id: int
    kind: MemoryKind
    source_id: str
    chunk_no: int
    session_id: str | None
    visibility: str | None
    source_at: datetime
    embedded: bool
    excluded: list[Excluded]
    # Untrusted text, cut at ``memory_view.MAX_CONTENT_CHARS``.
    content: str
    truncated: bool
    source: SourceOut | None


class MemorySearchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    q: str = Field(min_length=1, max_length=MAX_QUERY)
    # None: every kind.
    kinds: list[MemoryKind] | None = Field(
        default=None, min_length=1, max_length=len(memory_view.MEMORY_KINDS)
    )


class MemoryHitOut(_FromService):
    id: int
    kind: MemoryKind
    source_id: str
    session_id: str | None
    source_at: datetime
    score: float
    content: str
    truncated: bool


class MemorySearchOut(_FromService):
    # "text_only" when the query could not be embedded; ``note`` says why.
    mode: str
    note: str | None
    hits: list[MemoryHitOut]


@router.get("/projects/{slug}/knowledge/inventory", response_model=Inventory)
async def inventory(slug: str, db: Db, settings: SettingsDep) -> Inventory:
    project = await projects.get_by_slug(db, slug)
    found = await inventory_view.inventory(db, settings, project.project_id)
    return Inventory.model_validate(found)


@router.get("/projects/{slug}/knowledge/memory", response_model=MemoryPage)
async def memory(
    slug: str,
    db: Db,
    settings: SettingsDep,
    # Repeatable (``?kind=a&kind=b``); absent: every kind.
    kind: Annotated[
        list[MemoryKind] | None, Query(max_length=len(memory_view.MEMORY_KINDS))
    ] = None,
    before: Annotated[int | None, Query(ge=1, le=MAX_CHUNK_ID)] = None,
    # true: only the chunks search_history skips; false: only those it finds.
    skipped: bool | None = None,
    # true: only embedded chunks; false: only those waiting for the worker.
    embedded: bool | None = None,
    # Only chunks whose source is at least this recent.
    since: AwareDatetime | None = None,
) -> MemoryPage:
    project = await projects.get_by_slug(db, slug)
    found = await memory_view.chunks(
        db,
        settings,
        project.project_id,
        kinds=kind,
        before=before,
        skipped=skipped,
        embedded=embedded,
        since=since,
    )
    return MemoryPage.model_validate(found)


@router.get("/projects/{slug}/knowledge/memory/{chunk_id}", response_model=ChunkDetail)
async def memory_chunk(
    slug: str,
    chunk_id: Annotated[int, Path(ge=1, le=MAX_CHUNK_ID)],
    db: Db,
    settings: SettingsDep,
) -> ChunkDetail:
    project = await projects.get_by_slug(db, slug)
    found = await memory_view.chunk(db, settings, project.project_id, chunk_id)
    if found is None:
        raise NotFound("no such chunk in this project")
    return ChunkDetail.model_validate(found)


@router.post("/projects/{slug}/knowledge/memory/search", response_model=MemorySearchOut)
async def memory_search(
    slug: str, body: MemorySearchIn, db: Db, settings: SettingsDep, ai: Ai
) -> MemorySearchOut:
    """A read: the query is embedded like the chat's, and nothing is stored."""
    project = await projects.get_by_slug(db, slug)
    found = await memory_view.search_memory(
        db, ai, settings, project.project_id, body.q, body.kinds
    )
    return MemorySearchOut.model_validate(found)
