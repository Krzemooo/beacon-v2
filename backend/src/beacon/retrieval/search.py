"""Hybrid search over past work: vectors and full text, fused by rank.

Two lists are asked for:

* the 50 chunks nearest to the query's embedding (cosine distance, the
  ``<=>`` operator of pgvector), which finds paraphrases ("why did the
  deploy fail" finds "the rollout broke because ...", even across Polish
  and English);
* the 50 best full-text matches (``ts_rank_cd`` over
  ``websearch_to_tsquery('simple', q)``), which finds exact names a vector
  blurs: a repository, an error code, a file name.

They are merged by **reciprocal-rank fusion**: each chunk scores
``1 / (60 + rank)`` in each list it appears in, summed. Only ranks count,
so the two lists' incomparable scores never need calibrating, and a chunk
near the top of both wins.

The query is embedded **with** ``BEACON_AI_EMBED_QUERY_PREFIX`` (documents
were embedded without it). When the embedder is down or not configured,
the search runs on full text alone and says so (``mode = "text_only"``).
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.ai.client import AiClient, AiFailed, AiUnavailable
from beacon.config import Settings
from beacon.ledger.queries import visibilities

RRF_K = 60
CANDIDATES = 50
MAX_RESULTS = 10


@dataclass(frozen=True)
class Hit:
    id: int
    source_kind: str
    source_id: str
    project: str | None
    session_id: str | None
    source_at: datetime
    content: str
    score: float


@dataclass(frozen=True)
class Found:
    hits: list[Hit]
    # "hybrid", or "text_only" when the query could not be embedded.
    mode: str
    note: str | None = None


def _vector_literal(vector: list[float]) -> str:
    """pgvector's text form, ``[0.1,0.2,...]``, cast to ``vector`` in SQL."""
    return "[" + ",".join(f"{v:.7g}" for v in vector) + "]"


# The filters every candidate list applies. A ledger entry is re-checked
# against the ledger itself: it may have been retracted or quarantined, or
# be of a visibility the chat's audience may not read, since it was queued.
_FILTERS = """
    (CAST(:pid AS text) IS NULL OR e.project_id = :pid)
    AND (CAST(:since AS timestamptz) IS NULL OR e.source_at >= :since)
    AND (CAST(:kinds AS text[]) IS NULL OR e.source_kind = ANY(:kinds))
    AND (e.source_kind <> 'ledger_entry' OR EXISTS (
        SELECT 1 FROM ledger l
        WHERE l.project_id = e.project_id AND l.id = e.source_id
          AND l.visibility = ANY(:vis)
          AND NOT EXISTS (SELECT 1 FROM ledger_retracted r
                          WHERE r.project_id = l.project_id AND r.entry_id = l.id)
          AND NOT EXISTS (SELECT 1 FROM ledger_quarantine q
                          WHERE q.lifted_at IS NULL
                            AND (q.project_id IS NULL OR q.project_id = l.project_id)
                            AND ((q.source_kind = 'machine' AND q.source_id = l.machine_id)
                              OR (q.source_kind = 'session' AND q.source_id = l.session_id)))))
    AND (e.source_kind <> 'kb_page' OR EXISTS (
        SELECT 1 FROM kb_pages k
        WHERE k.path = e.source_id AND k.deleted_at IS NULL AND k.shared_body IS NOT NULL))
"""

_VECTOR = f"""
    SELECT e.id, row_number() OVER (ORDER BY e.embedding <=> CAST(:qvec AS vector)) AS rank
    FROM embeddings e
    WHERE e.embedding IS NOT NULL AND {_FILTERS}
    ORDER BY e.embedding <=> CAST(:qvec AS vector)
    LIMIT {CANDIDATES}
"""
_NO_VECTOR = "SELECT NULL::bigint AS id, NULL::bigint AS rank WHERE false"
_TEXT = f"""
    SELECT e.id, row_number() OVER (
        ORDER BY ts_rank_cd(e.content_tsv, websearch_to_tsquery('simple', :q)) DESC, e.id DESC
    ) AS rank
    FROM embeddings e
    WHERE e.content_tsv @@ websearch_to_tsquery('simple', :q) AND {_FILTERS}
    ORDER BY ts_rank_cd(e.content_tsv, websearch_to_tsquery('simple', :q)) DESC, e.id DESC
    LIMIT {CANDIDATES}
"""


def _sql(with_vectors: bool) -> str:
    # A CTE ("WITH name AS (...)") names each candidate list, so the final
    # SELECT reads like the description above.
    return f"""
    WITH vec AS ({_VECTOR if with_vectors else _NO_VECTOR}),
         txt AS ({_TEXT}),
         fused AS (
             SELECT id, sum(1.0 / ({RRF_K} + rank)) AS score
             FROM (SELECT id, rank FROM vec UNION ALL SELECT id, rank FROM txt) ranked
             GROUP BY id
         )
    SELECT e.id, e.source_kind, e.source_id, p.slug AS project, e.session_id, e.source_at,
           e.content, f.score
    FROM fused f
    JOIN embeddings e ON e.id = f.id
    LEFT JOIN projects p ON p.project_id = e.project_id
    ORDER BY f.score DESC, e.source_at DESC
    LIMIT :limit
    """


async def search(
    db: AsyncSession,
    ai: AiClient | None,
    settings: Settings,
    query: str,
    *,
    project_id: str | None = None,
    since: datetime | None = None,
    kinds: list[str] | None = None,
    limit: int = MAX_RESULTS,
    vector: list[float] | None = None,
) -> Found:
    """``vector``: the query already embedded, for a caller that must bound
    the time the embedder may take (``retrieval/pack.py``)."""
    note = None
    if vector is None:
        if ai is not None and settings.ai_embed_model is not None:
            try:
                [vector] = await ai.embed([query], query=True)
            except (AiFailed, AiUnavailable) as exc:
                note = f"the embedding model is unavailable ({exc}); full-text matches only"
        else:
            note = "no embedding model is configured; full-text matches only"
    params: dict[str, Any] = {
        "q": query,
        "pid": project_id,
        "since": since,
        "kinds": kinds,
        "vis": visibilities(settings.ai_ledger_audience),
        "limit": min(limit, MAX_RESULTS),
    }
    if vector is not None:
        params["qvec"] = _vector_literal(vector)
    rows = await db.execute(text(_sql(vector is not None)), params)
    hits = [
        Hit(
            id=r.id,
            source_kind=r.source_kind,
            source_id=r.source_id,
            project=r.project,
            session_id=r.session_id,
            source_at=r.source_at,
            content=r.content,
            score=float(r.score),
        )
        for r in rows
    ]
    return Found(hits=hits, mode="hybrid" if vector is not None else "text_only", note=note)
