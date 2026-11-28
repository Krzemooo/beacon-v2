"""A human's answer to a page Beacon stopped writing (PLAN-007 §2.4).

The panel shows a page in ``conflict`` (or ``error``) state with buttons:

* **Overwrite**: take the page as it is now as the new baseline and write
  Beacon's version over it right away. The human's edit is replaced; that
  is what they asked for.
* **Detach**: Beacon stops writing the page for good; the page becomes the
  human's. Beacon writes nothing else in its place.
* **Resume** (for a detached page, or one in error): take the current page
  as the baseline and let the next writer cycle continue as usual.

Overwrite and Resume re-read the page first, so the guard's usual check
still applies: if a human edits it again between the re-read and the
write, that is a new conflict, not a silent overwrite. Every choice is
audited as ``kb.resolve``.
"""

from datetime import datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import audit
from beacon.auth.principals import Principal
from beacon.config import Settings
from beacon.errors import BadGateway, Conflict, NotFound
from beacon.kb import events, render_log, writer, writes
from beacon.kb.base import KbError, KnowledgeBase
from beacon.models import KbWrite, Project

Action = Literal["overwrite", "detach", "resume"]

# Which states each action may start from.
ALLOWED: dict[Action, frozenset[str]] = {
    "overwrite": frozenset(["conflict", "error", "detached"]),
    "detach": frozenset(["ok", "conflict", "error"]),
    "resume": frozenset(["detached", "error"]),
}


async def _rebaseline(kb: KnowledgeBase, row: KbWrite) -> None:
    """The page as it is now becomes what the guard compares against.
    ``content_sha256=None`` makes the next write a real write."""
    try:
        page = await kb.read(row.path)
    except KbError as exc:
        raise BadGateway(f"the KB could not be read: {exc}") from None
    row.recorded_last_modified = page.last_modified if page is not None else None
    row.content_sha256 = None
    row.state = "ok"
    row.conflict_at = None
    row.last_error = None


async def resolve(
    db: AsyncSession,
    kb: KnowledgeBase,
    write_id: int,
    action: Action,
    actor: Principal,
    *,
    now: datetime,
    settings: Settings,
) -> KbWrite:
    """Apply ``action`` to the owned page ``write_id``. The caller commits."""
    row = await db.scalar(select(KbWrite).where(KbWrite.id == write_id).with_for_update())
    if row is None:
        raise NotFound(f"no Beacon page #{write_id}")
    previous = row.state
    if previous not in ALLOWED[action]:
        raise Conflict(f"cannot {action} a page in state {previous!r}")
    if action != "detach" and not kb.writable:
        raise Conflict("KB writes are off (BEACON_KB_WRITE_URL is not set)")

    outcome = None
    if action == "detach":
        row.state = "detached"
        row.last_error = None
    else:
        await _rebaseline(kb, row)
        if action == "overwrite":
            project = await db.get_one(Project, row.project_id)
            if project.kb_path is not None:
                done = await writer.rewrite(
                    db,
                    kb,
                    project,
                    row,
                    now=now,
                    zone=render_log.local_zone(),
                    settings=settings,
                )
                outcome = done.result.outcome if done is not None else None
    audit.record(
        db,
        actor,
        writes.RESOLVE,
        target=row.path,
        payload={"action": action, "from": previous, "write": outcome},
    )
    await events.announce(db, events.RESOLVED, project_id=row.project_id, path=row.path)
    return row
