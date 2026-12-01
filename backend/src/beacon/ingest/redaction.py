"""Credential-shaped text in hook events, replaced before it is stored.

Used by the ingest for every new event and by the ``redact_stored_events``
job for rows stored before the ingest did this, so a new row and an old one
are redacted by exactly the same rules and limits.
"""

from typing import Any

from beacon import secret_scan

# The longest stored message, transcript turn and tmux capture: a longer
# message or capture is cut, a longer turn is refused by the ingest.
MESSAGE_LIMIT = 8000
TURN_LIMIT = 4000
CAPTURE_LIMIT = 4000
# What the session list shows of a session's last message; the session page has all of it.
LIST_MESSAGE_LIMIT = 600
CUT_MARKER = "…"


def cut(text: str, limit: int) -> str:
    """``text`` unchanged if it fits in ``limit`` characters, else cut so that it is at most
    ``limit`` long and ends in ``…``. The marker is how the panel (and the reporter, which does
    the same on the machine) tells a cut message from a short one without knowing the limit."""
    return text if len(text) <= limit else text[: limit - 1] + CUT_MARKER


def redact_text(text: str, limit: int) -> str:
    """``text`` with credential-shaped spans replaced by the scanner's marker,
    or entirely replaced if it cannot be scanned. Never raises.

    The outbound rules, not the entry rules: a command line is where
    ``GITHUB_TOKEN=...`` and ``--token=...`` turn up, and only the outbound set
    has ``token-assignment``. Cut to ``limit`` again afterwards (ending in ``…``,
    see ``cut``), because a short secret becomes the longer marker.
    """
    return cut(secret_scan.redact_or_withhold(text, secret_scan.OUTBOUND_RULES), limit)


def redact_turns(turns: list[Any]) -> list[Any]:
    """A stored transcript (``[{"role": ..., "text": ...}, ...]``) with every
    turn's text redacted. Anything that is not such a turn is left as it is."""
    return [
        {**turn, "text": redact_text(turn["text"], TURN_LIMIT)}
        if isinstance(turn, dict) and isinstance(turn.get("text"), str)
        else turn
        for turn in turns
    ]


def redact_capture(tmux: dict[str, Any]) -> dict[str, Any]:
    """A stored tmux capture (``{"target": ..., "capture": ...}``) with the
    captured text redacted. A capture without such text is left as it is."""
    if not isinstance(tmux.get("capture"), str):
        return tmux
    return {**tmux, "capture": redact_text(tmux["capture"], CAPTURE_LIMIT)}
