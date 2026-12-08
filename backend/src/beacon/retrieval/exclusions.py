"""Why ``search_history`` skips a stored chunk: one SQL predicate per reason.

Search (``retrieval/search.py``) keeps a chunk only when no reason applies;
the panel's memory view (``retrieval/memory_view.py``) shows which ones do.
Both build their SQL from these fragments, so the two cannot drift apart.

The fragments are SQL text over two aliases: ``e`` is the ``embeddings`` row
and ``l`` its ledger entry (ledger chunks only; ``LEDGER_OF_CHUNK`` joins
them). ``:vis`` is bound to the visibilities the chat's audience may read
(``ledger.queries.visibilities``). A ledger chunk is re-checked against the
ledger itself because the entry may have been retracted or quarantined since
it was queued; a KB page chunk because its page may no longer be shared.
"""

from typing import Final, Literal

# The reasons, in the order the panel lists them.
Excluded = Literal["retracted", "quarantined", "audience", "not_shared"]

# The ledger entry a ``ledger_entry`` chunk was cut from.
LEDGER_OF_CHUNK: Final = "l.project_id = e.project_id AND l.id = e.source_id"

# The chat's audience may read the entry.
LEDGER_VISIBLE: Final = "l.visibility = ANY(:vis)"

LEDGER_RETRACTED: Final = """EXISTS (
    SELECT 1 FROM ledger_retracted r
    WHERE r.project_id = l.project_id AND r.entry_id = l.id)"""

# A live quarantine of the entry's machine or session, in its project or in all.
LEDGER_QUARANTINED: Final = """EXISTS (
    SELECT 1 FROM ledger_quarantine q
    WHERE q.lifted_at IS NULL
      AND (q.project_id IS NULL OR q.project_id = l.project_id)
      AND ((q.source_kind = 'machine' AND q.source_id = l.machine_id)
        OR (q.source_kind = 'session' AND q.source_id = l.session_id)))"""

# The page still exists and its owner still shares it (Beacon keeps its text).
KB_PAGE_SHARED: Final = """EXISTS (
    SELECT 1 FROM kb_pages k
    WHERE k.path = e.source_id AND k.deleted_at IS NULL AND k.shared_body IS NOT NULL)"""
