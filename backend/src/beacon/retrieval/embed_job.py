"""``embed_backlog``: give the queued chunks their vectors.

Every minute (while an embedding model is configured) the job claims up to
``BATCH`` rows with ``embedding IS NULL`` using ``FOR UPDATE SKIP LOCKED``:
a second worker running the same job skips the locked rows and takes the
next ones, so no row is embedded twice. Documents are embedded **without**
the query prefix (``BEACON_AI_EMBED_QUERY_PREFIX`` is for queries only).

When the embedder fails (down, or a model with the wrong number of
dimensions) the job raises: the worker retries it later with backoff
(``jobs.attempts`` grows) and the rows stay as they were. Search keeps
working meanwhile, full-text only.
"""

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.ai import client
from beacon.ai.client import AiClient, AiFailed, AiUnavailable
from beacon.config import Settings, get_settings
from beacon.models import Embedding
from beacon.retrieval.enqueue import embed_on
from beacon.worker.registry import periodic

log = logging.getLogger(__name__)

BATCH = 32
# Batches per run: the job's whole transaction commits at the end, so a run
# stays short (and a failure late in a run keeps the batches before it).
MAX_BATCHES = 8


async def embed_batch(db: AsyncSession, ai: AiClient, settings: Settings) -> int:
    """Embed one batch (the caller commits); returns how many rows. Raises
    AiFailed / AiUnavailable with nothing written."""
    rows = (
        await db.scalars(
            select(Embedding)
            .where(Embedding.embedding.is_(None))
            .order_by(Embedding.id)
            .limit(BATCH)
            .with_for_update(skip_locked=True)
        )
    ).all()
    if not rows:
        return 0
    vectors = await ai.embed([row.content for row in rows], query=False)
    now = datetime.now(UTC)
    for row, vector in zip(rows, vectors, strict=True):
        row.embedding = vector
        row.embed_model = settings.ai_embed_model
        row.embedded_at = now
    await db.flush()
    return len(rows)


async def drain(
    db: AsyncSession, ai: AiClient, settings: Settings, max_batches: int = MAX_BATCHES
) -> int:
    done = 0
    for number in range(max_batches):
        try:
            count = await embed_batch(db, ai, settings)
        except (AiFailed, AiUnavailable) as exc:
            if number == 0:
                # Nothing done: fail the job, so the worker backs off.
                raise
            # Keep what the earlier batches did; the next run retries.
            log.warning("embedding stopped after %s rows: %s", done, exc)
            break
        done += count
        if count < BATCH:
            break
    return done


async def backlog(db: AsyncSession) -> int:
    """How many chunks wait for a vector (shown in /api/ai/status)."""
    count = await db.scalar(
        select(func.count()).select_from(Embedding).where(Embedding.embedding.is_(None))
    )
    return int(count or 0)


@periodic("embed_backlog", every=60, timeout=120, when=embed_on)
async def embed_backlog(db: AsyncSession, payload: dict[str, Any]) -> None:
    settings = get_settings()
    await drain(db, client.shared(settings), settings)
