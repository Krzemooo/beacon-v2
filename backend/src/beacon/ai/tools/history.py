"""``search_history``: the chat's memory of past work (hybrid search).

Offered only when an embedding model is configured: without one nothing is
queued for search at all (``retrieval/enqueue.py``), so the tool could only
come back empty. Results are transcript windows, tasks, ledger entries and
chat summaries: written by agents and sessions, so **untrusted** and fenced.
"""

from datetime import UTC, date, datetime, time
from typing import Literal

from pydantic import Field

from beacon import projects
from beacon.ai import fence
from beacon.ai.tools.read import (
    Args,
    ToolContext,
    ToolOutput,
    ToolRefused,
    page,
    read_tool,
    untrusted,
)
from beacon.config import Settings
from beacon.errors import DomainError
from beacon.retrieval import search
from beacon.retrieval.search import Hit

# Each passage clipped, so ten of them fit in one tool result.
MAX_PASSAGE = 900

Kind = Literal["transcript_window", "task_result", "chat_summary", "ledger_entry", "kb_page"]


class SearchHistoryArgs(Args):
    query: str = Field(
        min_length=1,
        max_length=300,
        description="A question or the exact words to find (names, errors, file names).",
    )
    project: str | None = Field(default=None, max_length=100, description="Only this project.")
    since: date | None = Field(default=None, description="Only work from this day on (YYYY-MM-DD).")
    kind: Kind | None = Field(default=None, description="Only one kind of source.")
    limit: int = Field(default=8, ge=1, le=search.MAX_RESULTS)


def history_on(settings: Settings) -> bool:
    return settings.ai_embed_model is not None


def _source(hit: Hit) -> str:
    """Where a passage came from, in words the panel and the model share."""
    if hit.source_kind == "transcript_window":
        return f"session {hit.session_id} (event {hit.source_id})"
    if hit.source_kind == "task_result":
        return f"task {hit.source_id}"
    if hit.source_kind == "chat_summary":
        return f"conversation {hit.source_id}"
    if hit.source_kind == "kb_page":
        return f"knowledge-base page {hit.source_id}"
    return f"ledger entry {hit.source_id}"


@read_tool("search_history", SearchHistoryArgs, enabled=history_on)
async def search_history(ctx: ToolContext, args: SearchHistoryArgs) -> ToolOutput:
    """Search past work: session transcripts, tasks and their results, ledger
    entries and earlier chat summaries, by meaning and by exact words. Each
    result says where it came from and when. Use it for "have we seen this
    before", "what did we decide", "when did X break"."""
    project_id = None
    if args.project is not None:
        try:
            project_id = (await projects.get_by_slug(ctx.db, args.project)).project_id
        except DomainError as exc:
            raise ToolRefused(exc.message) from None
    since = datetime.combine(args.since, time.min, tzinfo=UTC) if args.since else None
    found = await search.search(
        ctx.db,
        ctx.ai,
        ctx.settings,
        args.query,
        project_id=project_id,
        since=since,
        kinds=[args.kind] if args.kind else None,
        limit=args.limit,
    )
    items = [
        {
            "source": _source(hit),
            "kind": hit.source_kind,
            "project": hit.project,
            "date": hit.source_at.date().isoformat(),
            "text": fence.clip(hit.content, MAX_PASSAGE),
            "score": round(hit.score, 4),
        }
        for hit in found.hits
    ]
    payload = {"mode": found.mode, "note": found.note, **page(items, 0)}
    return untrusted(payload, f"{len(items)} passages ({found.mode})", "history")
