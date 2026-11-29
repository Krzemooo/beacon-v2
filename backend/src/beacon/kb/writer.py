"""The KB writer (``kb.write``, every 5 min while KB writes are on): the
Beacon-owned pages of every linked project.

Per project:

* ``80-Agents/digest`` (``render_digest``);
* ``80-Agents/log/<today>`` once the day has any knowledge entry;
* from 00:15 local time, ``log/<yesterday>`` one last time, then marked
  ``frozen``: the guard never touches a frozen page again. Fifteen minutes
  leave room for an entry recorded just before midnight that commits late.

Every write goes through the guard, so a page a human edited is never
overwritten; an unchanged page is not written at all.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.config import Settings
from beacon.kb import guard, paths, render_digest, render_log
from beacon.kb.base import KnowledgeBase
from beacon.models import KbWrite, Project

FREEZE_AFTER = time(0, 15)
WRITTEN = frozenset(["created", "replaced", "unchanged"])


@dataclass(frozen=True)
class PageWrite:
    path: str
    result: guard.GuardResult


async def write_digest(
    db: AsyncSession, kb: KnowledgeBase, project: Project, *, now: datetime, settings: Settings
) -> PageWrite:
    assert project.kb_path is not None
    page, withheld = await render_digest.build(db, project, now=now, settings=settings)
    path = paths.owned_page(project.kb_path, "digest")
    result = await guard.write_owned_page(
        db,
        kb,
        project_id=project.project_id,
        path=path,
        kind="digest",
        text=render_digest.render(page),
        now=now,
        withheld=withheld,
    )
    return PageWrite(path, result)


async def write_log(
    db: AsyncSession,
    kb: KnowledgeBase,
    project: Project,
    *,
    now: datetime,
    zone: tzinfo,
    settings: Settings,
    yesterday: bool = False,
    day: date | None = None,
) -> PageWrite | None:
    """Today's log (or, with ``yesterday`` or an earlier ``day``, the final
    version of that day's, which is then frozen). None when there is
    nothing to do."""
    assert project.kb_path is not None
    today = now.astimezone(zone).date()
    if day is None:
        day = today - (timedelta(days=1) if yesterday else timedelta(0))
    path = paths.owned_page(project.kb_path, render_log.page_name(day))
    row = await db.scalar(select(KbWrite).where(KbWrite.path == path))
    if row is not None and row.state in guard.HANDS_OFF:
        return None
    page, withheld = await render_log.build(db, project, day, zone=zone, settings=settings)
    if not page.lines and row is None:
        return None  # no entries that day: no page
    result = await guard.write_owned_page(
        db,
        kb,
        project_id=project.project_id,
        path=path,
        kind="daily_log",
        text=render_log.render(page),
        now=now,
        day=day,
        withheld=withheld,
    )
    if day < today and result.outcome in WRITTEN and result.write is not None:
        result.write.state = "frozen"
    return PageWrite(path, result)


async def write_project(
    db: AsyncSession,
    kb: KnowledgeBase,
    project: Project,
    *,
    now: datetime,
    zone: tzinfo,
    settings: Settings,
) -> list[PageWrite]:
    """Write the project's pages, committing after each one.

    This is a deliberate exception to "the caller commits" (the worker's
    ``kb.write`` job is the caller): a page written to the KB cannot be
    rolled back with the database, so its baseline must be committed
    straight away. Otherwise a timeout or a crash on a later page would
    discard the baselines of the pages already written, and the next cycle
    would report each of them as "edited outside Beacon". For the same
    reason the guard commits a page's write-ahead marker (``attempt_sha256``)
    just before it PUTs the page.
    """
    done = [await write_digest(db, kb, project, now=now, settings=settings)]
    await db.commit()
    if now.astimezone(zone).time() >= FREEZE_AFTER:
        final = await write_log(
            db, kb, project, now=now, zone=zone, settings=settings, yesterday=True
        )
        await db.commit()
        if final is not None:
            done.append(final)
    today = await write_log(db, kb, project, now=now, zone=zone, settings=settings)
    await db.commit()
    if today is not None:
        done.append(today)
    return done


async def rewrite(
    db: AsyncSession,
    kb: KnowledgeBase,
    project: Project,
    row: KbWrite,
    *,
    now: datetime,
    zone: tzinfo,
    settings: Settings,
) -> PageWrite | None:
    """Write one owned page now (after a human chose Overwrite)."""
    if row.kind == "digest":
        return await write_digest(db, kb, project, now=now, settings=settings)
    return await write_log(db, kb, project, now=now, zone=zone, settings=settings, day=row.day)


async def run(
    db: AsyncSession, kb: KnowledgeBase, *, now: datetime, zone: tzinfo, settings: Settings
) -> list[PageWrite]:
    """One writer cycle over every live, linked project. Commits after every
    page (see ``write_project``)."""
    projects = await db.scalars(
        select(Project)
        .where(Project.kb_path.is_not(None), Project.archived_at.is_(None))
        .order_by(Project.slug)
    )
    done: list[PageWrite] = []
    for project in list(projects):
        done += await write_project(db, kb, project, now=now, zone=zone, settings=settings)
    return done
