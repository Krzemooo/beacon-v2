"""The agent ledger: a per-project, append-only log of findings and decisions.

Agents of any vendor append entries and read back a budgeted, fenced digest;
only a human accepts decisions. Modules:

* ``schema.py``: what a client may send (closed vocabularies, size caps).
* ``secrets.py``: the secret scanner every entry passes before storage.
* ``append.py``: the append transaction (counter lock, idempotency, routing,
  the compacted view, retractions, NOTIFY), and the system append path.
* ``queries.py``: tail, get, current, search, the review queue.
* ``digest.py``: the digest renderer (pure) and its builder (database).
* ``review.py``: accept, reject, retract, quarantine (human decisions).
* ``partitions.py``: per-project and per-day partitions.
* ``jobs.py``: the ``ledger.partitions`` and ``ledger.checkpoint`` jobs.
* ``events.py``: the ``ledger`` notification kind and its events.

Design and safety notes: ``docs/ledger.md``.
"""
