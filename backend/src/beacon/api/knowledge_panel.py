"""The panel's view of a project's shared knowledge (all routes need the login).

* ``GET /projects/{slug}/knowledge``: the shared KB pages Beacon keeps for the
  project and how far their chunks are embedded.
* ``GET /projects/{slug}/knowledge/page?path=``: one page's kept text and chunks.
* ``POST /projects/{slug}/knowledge/preview``: the prompt a delegate would get
  for a task with the given title and brief.

Only panel users read these: a session asks for passages through
``/knowledge/search`` (``api/knowledge.py``), never for whole pages.
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel

from beacon import projects
from beacon.api.deps import CurrentUser, Db, SettingsDep
from beacon.api.knowledge import NEEDS_EMBEDDINGS, PassageOut
from beacon.board.service import Brief, Title
from beacon.errors import Conflict, NotFound
from beacon.retrieval import shared_view
from beacon.retrieval.enqueue import embed_on

router = APIRouter(tags=["knowledge"], dependencies=[CurrentUser])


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
