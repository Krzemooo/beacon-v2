"""Helpers for the tests of KB pages shared with delegates: a linked
project, a poll of a fake KB, the embedding queue and the pack."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.ai.client import AiClient
from beacon.config import Settings
from beacon.kb import poller
from beacon.kb.base import KnowledgeBase
from beacon.models import KbPage, Project
from beacon.retrieval import embed_job, enqueue, pack
from tests.board_helpers import fetch, run_db
from tests.ledger_helpers import make_project

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)

CONVENTIONS = "projects/demo/00-Canonical/test-conventions"
PRIVATE = "projects/demo/20-Research/salary-notes"
SHARED_PAGE = (
    "---\nvisibility: shared\n---\n# Test conventions\n\n"
    "Unit tests use pytest fixtures, never unittest.TestCase. One assert per behaviour.\n"
)


def link(settings: Settings, slug: str, kb_path: str) -> str:
    """Create the project and map it to ``kb_path``."""
    return link_existing(settings, make_project(settings, slug), kb_path)


def link_existing(settings: Settings, project_id: str, kb_path: str) -> str:
    async def go(db: AsyncSession) -> None:
        (await db.get_one(Project, project_id)).kb_path = kb_path

    run_db(settings, go)
    return project_id


def poll(settings: Settings, kb: KnowledgeBase, now: datetime = NOW) -> None:
    async def go(db: AsyncSession) -> None:
        await poller.poll(db, kb, now=now)

    run_db(settings, go)


def pages(settings: Settings) -> dict[str, KbPage]:
    async def go(db: AsyncSession) -> dict[str, KbPage]:
        return {row.path: row for row in await db.scalars(select(KbPage))}

    return run_db(settings, go)


def scan(settings: Settings) -> int:
    async def go(db: AsyncSession) -> int:
        return await enqueue.scan(db, settings, NOW)

    return run_db(settings, go)


def chunks(settings: Settings) -> list[Any]:
    return fetch(
        settings,
        "SELECT source_id, project_id, visibility, content FROM embeddings "
        "WHERE source_kind = 'kb_page' ORDER BY id",
    )


def embed_all(settings: Settings) -> None:
    async def go(db: AsyncSession) -> None:
        ai = AiClient(settings)
        try:
            await embed_job.drain(db, ai, settings, embed_job.MAX_BATCHES)
        finally:
            await ai.close()

    run_db(settings, go)


def knowledge(settings: Settings, project_id: str, query: str) -> str | None:
    async def go(db: AsyncSession) -> str | None:
        ai = AiClient(settings)
        try:
            return await pack.knowledge_for(db, ai, settings, project_id, query)
        finally:
            await ai.close()

    return run_db(settings, go)
