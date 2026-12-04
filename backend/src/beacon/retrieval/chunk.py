"""Cutting past work into chunks small enough to embed and to show.

A chunk is at most ``WINDOW_CHARS`` characters, and consecutive chunks of
one text overlap by ``OVERLAP_CHARS``, so a sentence cut at a boundary is
whole in one of them. Every chunk starts with a short header (``project >
session``) saying where it came from: the header is embedded too, so "what
did we do on beacon" finds beacon's chunks.

Pure functions, no database: easy to test, easy to change.
"""

import hashlib
from collections.abc import Iterable, Sequence
from typing import Any

WINDOW_CHARS = 1_200
OVERLAP_CHARS = 150
# A transcript turn longer than this is clipped before windowing: one huge
# pasted log should not become fifty chunks.
MAX_TURN_CHARS = 4_000


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def windows(text: str, size: int = WINDOW_CHARS, overlap: int = OVERLAP_CHARS) -> list[str]:
    """``text`` in pieces of at most ``size`` characters, each starting
    ``overlap`` characters before the previous one ended.

    A cut is moved back to the last line break (or else space) in the second
    half of the window, so words and, where possible, lines stay whole.
    """
    if size <= overlap:
        raise ValueError("size must be larger than overlap")
    text = text.strip()
    if not text:
        return []
    pieces = []
    start = 0
    while True:
        end = start + size
        if end >= len(text):
            pieces.append(text[start:].strip())
            break
        # rfind searches backwards between two positions: the best break
        # point in the second half of this window, if there is one.
        cut = text.rfind("\n", start + size // 2, end)
        if cut == -1:
            cut = text.rfind(" ", start + size // 2, end)
        if cut == -1:
            cut = end
        pieces.append(text[start:cut].strip())
        next_start = max(cut - overlap, start + 1)
        # Start the overlap at a word boundary too, if there is one.
        space = text.find(" ", next_start, cut)
        start = space + 1 if space != -1 else next_start
    return [p for p in pieces if p]


def with_header(header: str, body: str, size: int = WINDOW_CHARS) -> list[str]:
    """``body`` windowed so that header + window fits in ``size``."""
    header = header.strip()
    room = max(size - len(header) - 1, OVERLAP_CHARS * 2)
    return [f"{header}\n{piece}" for piece in windows(body, room)]


def header(*parts: str | None) -> str:
    return " > ".join(p for p in parts if p)


def transcript_text(turns: Sequence[Any]) -> str:
    """A transcript (``[{"role", "text"}, ...]`` as the reporter sends it)
    as plain lines, ``role: text``. Anything not shaped like a turn is
    skipped: this is data from a machine, never trusted to be well formed."""
    lines = []
    for turn in turns:
        if not isinstance(turn, dict):
            continue
        role = turn.get("role")
        text = turn.get("text")
        if not isinstance(role, str) or not isinstance(text, str) or not text.strip():
            continue
        lines.append(f"{role}: {text.strip()[:MAX_TURN_CHARS]}")
    return "\n".join(lines)


def transcript_windows(project: str | None, session_id: str, turns: Sequence[Any]) -> list[str]:
    return with_header(header(project, f"session {session_id}"), transcript_text(turns))


def task_chunks(
    project: str | None, title: str, brief: str, result: str | None, status: str
) -> list[str]:
    body = f"Brief: {brief}"
    if result:
        body += f"\nResult: {result}"
    return with_header(header(project, f"task ({status}): {title}"), body)


def ledger_chunks(
    project: str | None,
    entry_type: str,
    subject: str | None,
    summary: str,
    body: Iterable[Any],
) -> list[str]:
    parts = [summary]
    for part in body:
        if isinstance(part, dict) and isinstance(part.get("text"), str):
            parts.append(part["text"])
    label = f"ledger {entry_type}" + (f" [{subject}]" if subject else "")
    return with_header(header(project, label), "\n".join(parts))


def summary_chunks(title: str, summary: str) -> list[str]:
    return with_header(header("chat", title), summary)


# A shared KB page is cut finer than the rest: the pack hands a matched chunk
# over whole, and a delegate's brief has room for only a few of them.
KB_WINDOW_CHARS = 650
# The header (project > path > title) is clipped so that it never eats the
# window: ``with_header`` keeps at least 300 characters of text per chunk.
KB_HEADER_CHARS = 160


def kb_chunks(project: str | None, path: str, title: str | None, body: str) -> list[str]:
    """A shared KB page, each window headed with the page it came from and at
    most ``KB_WINDOW_CHARS`` long."""
    head = header(project, path, title)
    if len(head) > KB_HEADER_CHARS:
        head = head[: KB_HEADER_CHARS - 1] + "\u2026"
    return with_header(head, body, KB_WINDOW_CHARS)
