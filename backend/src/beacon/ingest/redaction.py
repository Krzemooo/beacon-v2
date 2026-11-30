"""Credential-shaped text in hook events, replaced before it is stored.

Used by the ingest for every new event and by the ``redact_stored_events``
job for rows stored before the ingest did this, so a new row and an old one
are redacted by exactly the same rules and limits.
"""

from typing import Any

from beacon import secret_scan

# The longest stored message and transcript turn: a longer message is cut, a
# longer turn is refused by the ingest.
MESSAGE_LIMIT = 2000
TURN_LIMIT = 4000


def redact_text(text: str, limit: int) -> str:
    """``text`` with credential-shaped spans replaced by the scanner's marker,
    or entirely replaced if it cannot be scanned. Never raises.

    The outbound rules, not the entry rules: a command line is where
    ``GITHUB_TOKEN=...`` and ``--token=...`` turn up, and only the outbound set
    has ``token-assignment``. Cut to ``limit`` again afterwards, because a
    short secret becomes the longer marker.
    """
    return secret_scan.redact_or_withhold(text, secret_scan.OUTBOUND_RULES)[:limit]


def redact_turns(turns: list[Any]) -> list[Any]:
    """A stored transcript (``[{"role": ..., "text": ...}, ...]``) with every
    turn's text redacted. Anything that is not such a turn is left as it is."""
    return [
        {**turn, "text": redact_text(turn["text"], TURN_LIMIT)}
        if isinstance(turn, dict) and isinstance(turn.get("text"), str)
        else turn
        for turn in turns
    ]
