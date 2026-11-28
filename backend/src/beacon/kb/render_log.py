"""``<kb_path>/80-Agents/log/YYYY-MM-DD.md``: the day's knowledge entries,
one line each (ADR-042 §2):

``seq · type · subject · summary · agent/model@machine · commit``, plus a
link to the panel when ``BEACON_PUBLIC_URL`` is set.

``status`` entries never go to the KB (they are heartbeats, not knowledge),
nor do checkpoints and retractions. ``private`` entries are excluded in
the query (``audience="kb"``).

**Days.** A day runs from local midnight to local midnight in the process
time zone (``TZ``, which compose sets). ``zoneinfo.ZoneInfo`` gives a
``tzinfo`` for a zone name; a ``datetime`` with one is *aware* and
converts correctly across daylight-saving changes, which adding a fixed
offset would not.
"""

import logging
import os
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.ext.asyncio import AsyncSession

from beacon.config import Settings
from beacon.kb import panel_url as kb_panel_url
from beacon.kb import sanitize
from beacon.kb.render_digest import (
    KB_AUDIENCE,
    MAX_PAGE_BYTES,
    Withheld,
    page_header,
    who_of,
)
from beacon.ledger import queries
from beacon.models import Project

log = logging.getLogger(__name__)

# Knowledge, as opposed to heartbeats (status) and Beacon's own bookkeeping.
LOG_TYPES = ("finding", "decision", "convention", "question", "answer", "handoff")
MAX_ENTRIES = 2_000


def local_zone() -> tzinfo:
    """The process time zone (``TZ``), UTC when unset or unknown."""
    name = os.environ.get("TZ", "").strip().lstrip(":")
    if not name:
        return UTC
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        log.warning("TZ=%r is not a known time zone; daily KB logs use UTC", name)
        return UTC


def day_bounds(day: date, zone: tzinfo) -> tuple[datetime, datetime]:
    """Local midnight to the next local midnight, as aware datetimes."""
    start = datetime.combine(day, time(0), tzinfo=zone)
    end = datetime.combine(day + timedelta(days=1), time(0), tzinfo=zone)
    return start, end


@dataclass(frozen=True)
class LogLine:
    seq: int
    type: str
    status: str | None
    subject: str | None
    summary: str
    who: str
    model: str | None
    commit: str | None
    entry_id: str


@dataclass(frozen=True)
class LogPage:
    name: str
    slug: str
    day: date
    lines: tuple[LogLine, ...]
    panel_url: str | None = None
    more: int = 0


def page_name(day: date) -> str:
    return f"log/{day.isoformat()}"


def _line(line: LogLine, slug: str, panel_url: str | None) -> str:
    kind = f"{line.type}/{line.status}" if line.status else line.type
    who = line.who
    if line.model:
        agent, _, machine = who.partition("@")
        who = f"{agent}/{line.model}@{machine}" if machine else f"{agent}/{line.model}"
    parts = [
        str(line.seq),
        kind,
        sanitize.inline(line.subject, 120) if line.subject else "—",
        sanitize.inline(line.summary),
        sanitize.inline(who, 100),
        sanitize.inline(line.commit, 12) if line.commit else "—",
    ]
    text = "- " + " · ".join(parts)
    if panel_url:
        text += f" · [panel]({panel_url}/projects/{slug}?tab=ledger&entry={line.entry_id})"
    return text


def render(page: LogPage) -> str:
    lines = list(page.lines)
    more = page.more
    while True:
        out = page_header(f"{sanitize.inline(page.name, 80)}: agent log {page.day.isoformat()}")
        out += [_line(line, page.slug, page.panel_url) for line in lines]
        if more:
            out.append(f"- … {more} more in the panel")
        text = "\n".join(out).rstrip() + "\n"
        if len(text.encode()) <= MAX_PAGE_BYTES or not lines:
            return text
        # Oldest first in a log; keep the start of the day, cut the end.
        lines.pop()
        more += 1


async def build(
    db: AsyncSession, project: Project, day: date, *, zone: tzinfo, settings: Settings
) -> tuple[LogPage, int]:
    """The day's page inputs and how many entries were withheld."""
    start, end = day_bounds(day, zone)
    withheld = Withheld()
    entries = withheld.keep(
        await queries.recorded_between(
            db,
            project.project_id,
            start=start,
            end=end,
            types=LOG_TYPES,
            audience=KB_AUDIENCE,
            limit=MAX_ENTRIES,
        )
    )
    lines = tuple(
        LogLine(
            seq=e.seq,
            type=e.type,
            status=e.status,
            subject=e.subject,
            summary=e.summary,
            who=who_of(e),
            model=e.model,
            commit=e.git_commit,
            entry_id=e.id,
        )
        for e in entries
    )
    page = LogPage(
        name=project.name,
        slug=project.slug,
        day=day,
        lines=lines,
        panel_url=kb_panel_url(settings),
    )
    return page, withheld.count
