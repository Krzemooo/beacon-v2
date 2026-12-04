"""The knowledge pack: the few shared KB passages that fit one task.

A delegate (a small local model, or DeepSeek by way of omp) starts a task
knowing little of the project. The pack is what Beacon adds to the task's
brief: up to ``MAX_PASSAGES`` passages of the project's own KB pages, chosen
by the task's title and brief, within ``MAX_CHARS``.

It draws on **one source only**: chunks of KB pages their owner marked
``visibility: shared`` (``kb/share.py``). Transcripts, task results, ledger
entries and chat summaries are embedded for the chat, never for a delegate,
because a delegate may run on a hosted model.

Built when the task is assigned, never when the hook fires: the hook may
make no network calls, and the embedder is one. Never fails an assignment:
no embedder, a slow or failing one, no shared pages, no project, all mean no
pack (``None``) and the brief goes out as it is.
"""

import asyncio
import re
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from beacon.ai.client import AiClient, AiFailed, AiUnavailable
from beacon.config import Settings
from beacon.models import AgentSession, Task
from beacon.retrieval import chunk, search
from beacon.retrieval.enqueue import embed_on

MAX_PASSAGES = 3
MAX_PER_PAGE = 2
# A ceiling: three whole chunks (650 characters each) come to 1,954.
MAX_CHARS = 2_000
# A shared page's chunks are cut to this size (chunk.kb_chunks), so a passage
# is a whole chunk. The clip below is only for a chunk stored before that.
PASSAGE_CHARS = chunk.KB_WINDOW_CHARS
# The full-text list asks for any of this many of the query's longer words.
MAX_TERMS = 24
MIN_TERM_CHARS = 4
# Candidates asked of the search, so that skipping a page's third chunk still
# leaves enough to fill the pack.
CANDIDATES = 8
QUERY_CHARS = 1_500
# The embedder gets this long. A task is assigned from a click, so a slow
# endpoint must not hold it up.
EMBED_TIMEOUT_SECONDS = 5.0

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_WORD = re.compile(r"\w+")


def text_query(query: str) -> str:
    """The full-text side of the search: *any* of the query's longer words.

    ``websearch_to_tsquery`` joins plain words with AND, so a whole brief
    would match no chunk and only the vectors would rank. Joined with ``or``,
    a chunk is found by any word and ranked by how many it covers. Only
    letters, digits and ``_`` get through, so nothing of the query can act as
    an operator; words shorter than ``MIN_TERM_CHARS`` are noise; the number
    of terms is bounded.
    """
    seen: dict[str, None] = {}
    for word in _WORD.findall(query.lower()):
        if len(word) >= MIN_TERM_CHARS:
            seen.setdefault(word)
    return " or ".join(list(seen)[:MAX_TERMS])


@dataclass(frozen=True)
class Passage:
    """One piece of a shared KB page: where it is from, and its text."""

    path: str
    text: str


async def passages_for(
    db: AsyncSession, ai: AiClient, settings: Settings, project_id: str, query: str
) -> list[Passage]:
    """The passages that fit ``query`` in one project (possibly none)."""
    query = query.strip()[:QUERY_CHARS]
    if not query or settings.ai_embed_model is None:
        return []
    try:
        async with asyncio.timeout(EMBED_TIMEOUT_SECONDS):
            [vector] = await ai.embed([query], query=True)
    except (AiFailed, AiUnavailable, TimeoutError):
        return []
    found = await search.search(
        db,
        None,
        settings,
        text_query(query),
        project_id=project_id,
        kinds=["kb_page"],
        limit=CANDIDATES,
        vector=vector,
    )
    passages: list[Passage] = []
    per_page: dict[str, int] = {}
    size = 0
    for hit in found.hits:
        if len(passages) == MAX_PASSAGES or per_page.get(hit.source_id, 0) == MAX_PER_PAGE:
            continue
        text = _CONTROL.sub("", hit.content).strip()
        if len(text) > PASSAGE_CHARS:
            text = text[: PASSAGE_CHARS - 1].rstrip() + "…"
        if size + len(text) > MAX_CHARS:
            continue
        passages.append(Passage(path=hit.source_id, text=text))
        per_page[hit.source_id] = per_page.get(hit.source_id, 0) + 1
        size += len(text) + 2
    return passages


async def lookup(
    db: AsyncSession, settings: Settings, project_id: str, query: str
) -> list[Passage]:
    """``passages_for`` with a client of its own, for callers that have none
    (a route, an MCP tool, the assignment of a task)."""
    ai = AiClient(settings)
    try:
        return await passages_for(db, ai, settings, project_id, query)
    finally:
        await ai.close()


def render(passages: list[Passage]) -> str | None:
    return "\n\n".join(p.text for p in passages) if passages else None


async def knowledge_for(
    db: AsyncSession, ai: AiClient, settings: Settings, project_id: str, query: str
) -> str | None:
    """The pack for ``query`` in one project as the text a brief carries, or None."""
    return render(await passages_for(db, ai, settings, project_id, query))


def task_query(title: str, brief: str) -> str:
    """What a task is searched by: the same text for an assignment and for the
    panel's preview of one."""
    return f"{title}\n{brief}"


async def for_task(
    db: AsyncSession, settings: Settings, task_id: str, session_id: str
) -> str | None:
    """The pack for a task about to be assigned to ``session_id``: the task's
    own project, else the session's."""
    if not embed_on(settings):
        return None
    task = await db.get(Task, task_id)
    if task is None:
        return None
    project_id = task.project_id
    if project_id is None:
        session = await db.get(AgentSession, session_id)
        project_id = session.project_id if session is not None else None
    if project_id is None:
        return None
    return render(await lookup(db, settings, project_id, task_query(task.title, task.brief)))
