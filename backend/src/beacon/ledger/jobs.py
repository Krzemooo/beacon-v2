"""The ledger's worker jobs.

* ``ledger.partitions`` (daily, and once when a worker starts): partitions
  for projects that have none, ephemeral day partitions for today and the
  next week, and dropping days older than
  ``BEACON_LEDGER_EPHEMERAL_RETENTION_DAYS``. Rows found in
  ``ephemeral_default`` mean the job did not run for a while: they are
  moved into their day's partition, and a ``ledger`` event
  (``default_partition_rows``) plus an error in the log raise the alarm; the
  panel shows it from ``GET /api/ledger/health``.
* ``ledger.checkpoint`` (hourly): for each project, a ``checkpoint`` entry
  once ``BEACON_LEDGER_CHECKPOINT_EVERY`` entries were appended since the
  last one, or once a day when anything changed. Its body is a
  **deterministic** render of the compacted view and the open questions:
  no LLM writes trusted memory.

Both take ``now`` from the payload when given (``beacon-worker run-once
ledger.partitions --now 2026-12-31``), so a test or an operator chooses the
moment instead of the clock; the logic itself never calls ``datetime.now``.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.config import get_settings
from beacon.domain.audience import Audience
from beacon.ledger import append, digest, events, partitions, queries
from beacon.models import LedgerCounter, Project
from beacon.worker.registry import periodic

log = logging.getLogger(__name__)

DAY = 24 * 3600
CHECKPOINT_SOURCE = "beacon://ledger/checkpoint"
# Checkpoints are rendered for the most restrictive reader, so a checkpoint
# can be shown to anybody.
CHECKPOINT_AUDIENCE: Audience = "cloud"


def payload_now(payload: dict[str, Any]) -> datetime:
    """``now`` from a job payload (an ISO date or datetime), else the clock."""
    value = payload.get("now")
    if not value:
        return datetime.now(UTC)
    parsed = datetime.fromisoformat(str(value))
    if len(str(value)) <= 10:  # a bare date: noon, so "today" is unambiguous
        parsed = datetime.combine(parsed.date(), time(12))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


async def run_partitions(db: AsyncSession, today: date) -> partitions.MaintenanceReport:
    settings = get_settings()
    report = await partitions.maintain(
        db, today, retention_days=settings.ledger_ephemeral_retention_days
    )
    if report.created_days or report.dropped_days or report.projects:
        log.info(
            "ledger partitions: %d project(s) reconciled, created %s, dropped %s",
            len(report.projects),
            report.created_days,
            report.dropped_days,
        )
    if report.default_rows:
        log.error(
            "%d ledger status rows are in ephemeral_default (no day partition)",
            report.default_rows,
        )
        await events.announce(db, None, None, events.DEFAULT_PARTITION_ROWS)
    return report


@periodic("ledger.partitions", every=DAY, timeout=120)
async def ledger_partitions(db: AsyncSession, payload: dict[str, Any]) -> None:
    await run_partitions(db, payload_now(payload).date())


# --- checkpoints ------------------------------------------------------------------


def render_checkpoint(
    current: list[digest.DigestLine], open_items: list[digest.DigestLine], covers: int
) -> str:
    """The checkpoint body: a pure function of the compacted view."""
    lines = [f"Ledger checkpoint through seq {covers}."]
    for title, items in (
        ("Current decisions and conventions:", current),
        ("Open questions and proposed decisions:", open_items),
    ):
        lines.append(title)
        lines.extend([digest.render_line(line) for line in items] or ["(none)"])
    return "\n".join(lines)


@dataclass(frozen=True)
class _Last:
    covers_until_seq: int
    recorded_at: datetime | None


async def _last_checkpoint(db: AsyncSession, project_id: str) -> _Last:
    row = (
        await db.execute(
            text(
                "SELECT covers_until_seq, recorded_at FROM ledger "
                "WHERE project_id = :pid AND type = 'checkpoint' ORDER BY seq DESC LIMIT 1"
            ),
            {"pid": project_id},
        )
    ).one_or_none()
    if row is None:
        return _Last(0, None)
    return _Last(int(row.covers_until_seq or 0), row.recorded_at)


async def checkpoint_project(
    db: AsyncSession, project: Project, now: datetime, every: int
) -> append.Appended | None:
    """Write a checkpoint when due; None when not."""
    pid = project.project_id
    last = await _last_checkpoint(db, pid)
    changes = (
        await db.execute(
            text(
                "SELECT count(*) AS n, min(recorded_at) AS first FROM ledger "
                "WHERE project_id = :pid AND seq > :covers AND type <> 'checkpoint'"
            ),
            {"pid": pid, "covers": last.covers_until_seq},
        )
    ).one()
    if not changes.n:
        return None
    since = last.recorded_at or changes.first
    if changes.n < every and now - since < timedelta(days=1):
        return None

    covers = await queries.as_of(db, pid)
    current = [
        item.accepted
        for item in await queries.current(
            db, pid, audience=CHECKPOINT_AUDIENCE, subjects_with="accepted"
        )
        if item.accepted is not None
    ]
    pending = [
        item.pending
        for item in await queries.current(
            db, pid, audience=CHECKPOINT_AUDIENCE, subjects_with="pending"
        )
        if item.pending is not None
    ]
    questions = await queries.open_questions(db, pid, audience=CHECKPOINT_AUDIENCE)
    open_items = sorted([*pending, *questions], key=lambda e: e.seq)
    body = render_checkpoint(
        [digest.DigestLine.of(e) for e in sorted(current, key=lambda e: e.subject or "")],
        [digest.DigestLine.of(e) for e in open_items],
        covers,
    )
    summary = (
        f"Checkpoint through #{covers}: {len(current)} current decision(s), "
        f"{len(questions)} open question(s), {len(pending)} proposal(s)"
    )
    return await append.append_system(
        db,
        pid,
        type="checkpoint",
        summary=summary,
        body=[{"kind": "text", "text": body}],
        covers_until_seq=covers,
        source=CHECKPOINT_SOURCE,
        trust="system",
        visibility="shared",
        now=now,
    )


async def run_checkpoints(db: AsyncSession, now: datetime, every: int) -> list[str]:
    """Checkpoint every live project that is due; returns their slugs."""
    rows = await db.scalars(
        select(Project)
        .join(LedgerCounter, LedgerCounter.project_id == Project.project_id)
        .where(Project.archived_at.is_(None))
        .order_by(Project.slug)
    )
    written = []
    for project in list(rows):
        if await checkpoint_project(db, project, now, every) is not None:
            written.append(project.slug)
    return written


@periodic("ledger.checkpoint", every=3600, timeout=120)
async def ledger_checkpoint(db: AsyncSession, payload: dict[str, Any]) -> None:
    await run_checkpoints(db, payload_now(payload), get_settings().ledger_checkpoint_every)
