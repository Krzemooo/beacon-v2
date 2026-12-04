"""What Beacon keeps of a project's shared KB pages, for the panel.

Three questions, one per function: which pages are kept and how far their
chunks are embedded (``shared_pages``), what one page's text and chunks are
(``page_detail``), and what prompt a delegate would get for a task
(``preview``). The predicate for "a shared page of this project" is the one
search applies (``retrieval/search.py``): a live page with kept text.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.board import directives
from beacon.config import Settings
from beacon.domain.directives import DirectiveKind
from beacon.hookout.compose import BUDGETS
from beacon.models import Directive, Embedding, KbPage
from beacon.retrieval import pack

# The panel lists this many pages; ``shared_total`` says how many there are.
MAX_PAGES = 500
# The tool whose hook budget the example prompt is cut to: a hosted model runs
# in omp, and omp takes as much context as any tool does.
PREVIEW_TOOL = "omp"
# Shown where a real prompt has a random id (``directives.render`` fences the
# text with it), and as the task's id.
PREVIEW_ID = "preview"


@dataclass(frozen=True)
class SharedPage:
    path: str
    title: str | None
    kind: str
    status: str | None
    chars: int
    shared_at: datetime | None
    chunks: int
    embedded: int


@dataclass(frozen=True)
class SharedPages:
    pages: list[SharedPage]
    # All of them, when the list was cut at ``MAX_PAGES``.
    total: int
    # Pages of the project whose text Beacon does not keep.
    not_shared: int


@dataclass(frozen=True)
class Chunk:
    text: str
    embedded: bool


@dataclass(frozen=True)
class PageDetail:
    path: str
    title: str | None
    body: str
    chunks: list[Chunk]


@dataclass(frozen=True)
class Preview:
    passages: list[pack.Passage]
    prompt: str
    budget: int


def _live(project_id: str) -> list[ColumnElement[bool]]:
    return [KbPage.project_id == project_id, KbPage.deleted_at.is_(None)]


def _own_chunks() -> ColumnElement[bool]:
    """The chunks cut from a page, joined to it."""
    return and_(
        Embedding.source_kind == "kb_page",
        Embedding.source_id == KbPage.path,
        Embedding.project_id == KbPage.project_id,
    )


async def shared_pages(db: AsyncSession, project_id: str) -> SharedPages:
    # count(col) skips NULLs: the chunks that have an embedding yet.
    rows = await db.execute(
        select(
            KbPage.path,
            KbPage.title,
            KbPage.kind,
            KbPage.status,
            func.length(KbPage.shared_body),
            KbPage.share_updated_at,
            func.count(Embedding.id),
            func.count(Embedding.embedding),
        )
        .outerjoin(Embedding, _own_chunks())
        .where(*_live(project_id), KbPage.shared_body.is_not(None))
        .group_by(KbPage.path)
        .order_by(KbPage.path)
        .limit(MAX_PAGES)
    )
    pages = [SharedPage(*row) for row in rows]
    total = await db.scalar(
        select(func.count())
        .select_from(KbPage)
        .where(*_live(project_id), KbPage.shared_body.is_not(None))
    )
    not_shared = await db.scalar(
        select(func.count())
        .select_from(KbPage)
        .where(*_live(project_id), KbPage.shared_body.is_(None))
    )
    return SharedPages(pages=pages, total=total or 0, not_shared=not_shared or 0)


async def page_detail(db: AsyncSession, project_id: str, path: str) -> PageDetail | None:
    """The page's kept text and its chunks, or None when it is not a shared
    page of this project (a private page's existence is not confirmed)."""
    page = await db.scalar(
        select(KbPage).where(
            KbPage.path == path, *_live(project_id), KbPage.shared_body.is_not(None)
        )
    )
    if page is None or page.shared_body is None:
        return None
    rows = await db.execute(
        select(Embedding.content, Embedding.embedding.is_not(None))
        .where(
            Embedding.source_kind == "kb_page",
            Embedding.source_id == path,
            Embedding.project_id == project_id,
        )
        .order_by(Embedding.chunk_no, Embedding.id)
    )
    return PageDetail(
        path=page.path,
        title=page.title,
        body=page.shared_body,
        chunks=[Chunk(text=text, embedded=embedded) for text, embedded in rows],
    )


async def preview(
    db: AsyncSession, settings: Settings, project_id: str, title: str, brief: str
) -> Preview:
    """The text a session would receive for a task with this title and brief,
    built by the code that builds the real one: the pack, then the directive's
    own rendering. Nothing is stored and nothing is sent to a session."""
    passages = await pack.lookup(db, settings, project_id, pack.task_query(title, brief))
    payload: dict[str, Any] = directives.validate(
        DirectiveKind.ASSIGN_TASK,
        {"task_id": PREVIEW_ID, "title": title, "brief": brief, "knowledge": pack.render(passages)},
    )
    # A transient row: never added to a session, so it is never written.
    directive = Directive(directive_id=PREVIEW_ID, kind=DirectiveKind.ASSIGN_TASK, payload=payload)
    budget = BUDGETS[PREVIEW_TOOL]
    return Preview(passages=passages, prompt=directives.render(directive, budget), budget=budget)
