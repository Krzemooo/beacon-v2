"""The ``redact_stored_events`` job: rows stored before the ingest redacted
hook text are rewritten in batches, once, with an audit row per batch."""

import asyncio
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.config import Settings
from beacon.db import create_engine, create_session_factory
from beacon.domain.status import SessionStatus
from beacon.ingest import redact_job
from beacon.models import AgentSession, Event
from beacon.secret_scan import WITHHELD
from beacon.worker import jobs
from beacon.worker.main import Worker
from beacon.worker.registry import handlers, schedule
from tests.board_helpers import fetch, now, run_db

# Synthetic values built from repeated characters: nothing here is a real credential.
GITHUB_TOKEN = "ghp_" + "a1" * 20
EXPORT = f"Bash: export GITHUB_TOKEN={'c3' * 10}"

# (session_id, last_message) and (event_id, session_id, message, transcript):
# the rows an older Beacon stored as the hooks sent them.
SESSIONS = [
    ("s1", f"Bash: echo {GITHUB_TOKEN}"),
    ("s2", "Bash: ls -la"),
    ("s3", None),
]
EVENTS: list[tuple[str, str, str | None, list[dict[str, str]] | None]] = [
    ("e1", "s1", EXPORT, None),
    (
        "e2",
        "s2",
        "Bash: ls -la",
        [{"role": "user", "text": f"use {GITHUB_TOKEN}"}, {"role": "assistant", "text": "ok"}],
    ),
    ("e3", "s3", "Bash: uv run pytest", None),
]


def _seed(settings: Settings) -> None:
    async def go(db: AsyncSession) -> None:
        at = now()
        for session_id, last_message in SESSIONS:
            db.add(
                AgentSession(
                    session_id=session_id,
                    machine="mac-mini",
                    tool="claude-code",
                    status=SessionStatus.WORKING,
                    last_message=last_message,
                    first_seen_at=at,
                    last_event_at=at,
                    last_event_received_at=at,
                )
            )
        await db.flush()
        for event_id, session_id, message, transcript in EVENTS:
            db.add(
                Event(
                    event_id=event_id,
                    session_id=session_id,
                    machine="mac-mini",
                    tool="claude-code",
                    status=SessionStatus.WORKING,
                    message=message,
                    event_at=at,
                    received_at=at,
                    transcript=transcript,
                )
            )

    run_db(settings, go)


def _run(settings: Settings, payload: dict[str, Any]) -> None:
    """Enqueue the job as an operator does and let a real worker run it, and
    every batch it enqueues, until the queue is empty."""

    async def go() -> None:
        engine = create_engine(settings.database_url)
        try:
            factory = create_session_factory(engine)
            async with factory() as db:
                await jobs.enqueue(db, redact_job.KIND, payload)
                await db.commit()
            worker = Worker(factory, settings)
            while await worker.run_once():
                pass
        finally:
            await engine.dispose()

    asyncio.run(go())


def _audit(settings: Settings) -> list[tuple[str, str, str]]:
    rows = fetch(settings, "SELECT actor_kind, action, target FROM audit ORDER BY id")
    return [(row.actor_kind, row.action, row.target) for row in rows]


def _versions(settings: Settings) -> dict[str, str]:
    """Each row's ``xmin``: it changes whenever the row is written."""
    rows = fetch(
        settings,
        "SELECT session_id AS id, xmin::text AS v FROM sessions "
        "UNION ALL SELECT event_id, xmin::text FROM events",
    )
    return {row.id: row.v for row in rows}


def test_the_job_redacts_stored_rows_in_batches(settings: Settings) -> None:
    _seed(settings)
    before = _versions(settings)

    _run(settings, {"batch_size": 2})

    sessions = fetch(settings, "SELECT session_id, last_message FROM sessions ORDER BY 1")
    assert [tuple(row) for row in sessions] == [
        ("s1", f"Bash: echo {WITHHELD}"),
        ("s2", "Bash: ls -la"),
        ("s3", None),
    ]
    events = fetch(settings, "SELECT event_id, message, transcript FROM events ORDER BY 1")
    assert [tuple(row) for row in events] == [
        ("e1", f"Bash: export GITHUB_{WITHHELD}", None),
        (
            "e2",
            "Bash: ls -la",
            [{"role": "user", "text": f"use {WITHHELD}"}, {"role": "assistant", "text": "ok"}],
        ),
        ("e3", "Bash: uv run pytest", None),
    ]
    # Rows the scanner leaves alone are never written.
    after = _versions(settings)
    assert {key for key in before if before[key] != after[key]} == {"s1", "e1", "e2"}
    # Two batches per table, each its own job and its own audit row.
    assert _audit(settings) == [
        ("system", redact_job.AUDIT_ACTION, "sessions: scanned 2, changed 1"),
        ("system", redact_job.AUDIT_ACTION, "sessions: scanned 1, changed 0"),
        ("system", redact_job.AUDIT_ACTION, "events: scanned 2, changed 2"),
        ("system", redact_job.AUDIT_ACTION, "events: scanned 1, changed 0"),
    ]
    jobs_left = fetch(
        settings,
        "SELECT count(*) AS n FROM jobs WHERE kind = :kind AND finished_at IS NULL",
        kind=redact_job.KIND,
    )
    assert jobs_left[0].n == 0


def test_a_second_run_writes_nothing(settings: Settings) -> None:
    _seed(settings)
    _run(settings, {"batch_size": 2})
    before = _versions(settings)

    _run(settings, {"batch_size": 2})

    assert _versions(settings) == before
    assert _audit(settings)[4:] == [
        ("system", redact_job.AUDIT_ACTION, "sessions: scanned 2, changed 0"),
        ("system", redact_job.AUDIT_ACTION, "sessions: scanned 1, changed 0"),
        ("system", redact_job.AUDIT_ACTION, "events: scanned 2, changed 0"),
        ("system", redact_job.AUDIT_ACTION, "events: scanned 1, changed 0"),
    ]


def test_the_audit_never_holds_the_text(settings: Settings) -> None:
    _seed(settings)

    _run(settings, {})

    rows = fetch(settings, "SELECT * FROM audit")
    assert len(rows) == 2  # one batch per table at the default size
    assert all(row.payload_digest for row in rows)
    stored = " ".join(str(value) for row in rows for value in row)
    assert GITHUB_TOKEN not in stored
    assert "c3c3" not in stored


def test_the_job_redacts_a_stored_tmux_capture(settings: Settings) -> None:
    _seed(settings)
    credential = {"target": "main:0.0", "capture": f"$ gh auth login --with-token {GITHUB_TOKEN}"}
    benign = {"target": "main:0.1", "capture": "$ uv run pytest -q\n12 passed"}

    async def add_captures(db: AsyncSession) -> None:
        at = now()
        for event_id, tmux in (("e4", credential), ("e5", benign)):
            db.add(
                Event(
                    event_id=event_id,
                    session_id="s3",
                    machine="mac-mini",
                    tool="claude-code",
                    status=SessionStatus.WAITING,
                    message="Claude is waiting for your input",
                    event_at=at,
                    received_at=at,
                    tmux=tmux,
                )
            )

    run_db(settings, add_captures)
    before = _versions(settings)

    _run(settings, {})

    captures = fetch(
        settings, "SELECT event_id, tmux FROM events WHERE tmux IS NOT NULL ORDER BY 1"
    )
    assert [tuple(row) for row in captures] == [
        ("e4", {"target": "main:0.0", "capture": f"$ gh auth login --with-token {WITHHELD}"}),
        ("e5", benign),
    ]
    after = _versions(settings)
    assert after["e5"] == before["e5"]
    assert _audit(settings)[-1] == (
        "system",
        redact_job.AUDIT_ACTION,
        "events: scanned 5, changed 3",
    )


@pytest.mark.parametrize(
    "payload",
    [{"table": "audit"}, {"batch_size": 0}, {"batch_size": 1001}, {"surprise": 1}],
    ids=["unknown-table", "empty-batch", "oversize-batch", "unknown-field"],
)
def test_a_malformed_payload_fails_without_writing(
    settings: Settings, payload: dict[str, Any]
) -> None:
    _seed(settings)
    before = _versions(settings)

    with pytest.raises(ValidationError):
        run_db(settings, lambda db: handlers[redact_job.KIND](db, payload))

    assert _versions(settings) == before
    assert _audit(settings) == []


def test_the_job_is_never_scheduled() -> None:
    assert redact_job.KIND in handlers
    assert redact_job.KIND not in schedule


def test_the_job_redacts_the_last_turn_message_and_leaves_the_rest_of_the_turn(
    settings: Settings,
) -> None:
    async def go(db: AsyncSession) -> None:
        at = now()
        db.add(
            AgentSession(
                session_id="s1",
                machine="mac-mini",
                tool="claude-code",
                status=SessionStatus.IDLE,
                last_message="Stop",
                last_turn_kind="prompt",
                last_turn_message=f"use {GITHUB_TOKEN} please",
                last_turn_at=at,
                first_seen_at=at,
                last_event_at=at,
                last_event_received_at=at,
            )
        )

    run_db(settings, go)
    [before] = fetch(settings, "SELECT xmin::text AS v FROM sessions")

    _run(settings, {})

    [row] = fetch(settings, "SELECT last_message, last_turn_kind, last_turn_message FROM sessions")
    assert tuple(row) == ("Stop", "prompt", f"use {WITHHELD} please")
    # A second run finds nothing to change: the row is not written again.
    [rewritten] = fetch(settings, "SELECT xmin::text AS v FROM sessions")
    _run(settings, {})
    [again] = fetch(settings, "SELECT xmin::text AS v FROM sessions")
    assert again.v == rewritten.v != before.v
