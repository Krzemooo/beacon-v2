"""The KB poller (``kb.poll``, every 60 s while a KB is configured).

One listing request per run (``X-Sync-Mode: true``), then:

1. every listed page gets a ``kb_pages`` row. Pages outside a linked
   project's ``kb_path`` are metadata only (path, lastModified, size): their
   bodies are never read. Beacon's own ``80-Agents/`` pages are metadata
   only too;
2. a page under a linked ``kb_path`` is read only when its ``lastModified``
   differs from the stored one (or it was never read, or it just became
   linked). Its front matter, title, kind (ADR / canonical / other), ADR
   number and status are stored;
3. pages gone from the listing get ``deleted_at``;
4. a Beacon-owned page whose listed ``lastModified`` is not the one Beacon
   recorded at its last write was edited (or deleted) by someone else: it
   is marked as a conflict before the writer runs into it;
5. an ADR whose status changed **to** ``superseded`` or ``rejected`` (from
   another status Beacon had already seen) becomes a ledger ``decision``
   entry with ``source=beacon://kb``, so agents learn in their next digest
   that a decision is no longer in force (ADR-042 §4). The first read of a
   page is its baseline and never counts as a change;
6. ``kb_sync_state`` and a ``kb`` ``sync`` event tell the panel how it went.

A page that cannot be read or parsed is logged and skipped; it never stops
the poll. A listing that fails is recorded in ``kb_sync_state`` and the run
ends there (the next minute tries again).
"""

import hashlib
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.kb import events, frontmatter, paths, share, writes
from beacon.kb.base import KbError, KnowledgeBase, PageMeta
from beacon.ledger import append
from beacon.ledger.digest import clean
from beacon.models import (
    KbAdrRequest,
    KbPage,
    KbSyncState,
    KbWrite,
    LedgerCurrent,
    LedgerEntry,
    Project,
)

log = logging.getLogger(__name__)

# The ledger source of entries the KB produced.
KB_SOURCE = "beacon://kb"
_SUBJECT_UNSAFE = re.compile(r"[^A-Za-z0-9._/:@+-]")


@dataclass
class PollReport:
    listed: int = 0
    # Page bodies read in this run.
    read: int = 0
    deleted: int = 0
    # (path, old status, new status) of ADRs whose status changed.
    transitions: list[tuple[str, str, str]] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    error: str | None = None


@dataclass(frozen=True)
class Linked:
    """A project with a KB space."""

    project_id: str
    kb_path: str


async def linked_projects(db: AsyncSession) -> list[Linked]:
    rows = await db.execute(
        select(Project.project_id, Project.kb_path)
        .where(Project.kb_path.is_not(None), Project.archived_at.is_(None))
        .order_by(Project.kb_path)
    )
    return [Linked(pid, kb_path) for pid, kb_path in rows if kb_path is not None]


async def sync_state(db: AsyncSession) -> KbSyncState:
    state = await db.get(KbSyncState, 1)
    if state is None:
        state = KbSyncState(id=1, pages_total=0, pages_indexed=0)
        db.add(state)
    return state


def _set_shared(row: KbPage, text: str | None, now: datetime, *, asked: bool = False) -> None:
    """Keep ``text`` as the page's shared text; a change (including clearing
    it) moves ``share_updated_at``, which ``embed_enqueue`` scans by.

    ``asked``: the page is marked shared. Even when nothing of it is kept
    (a credential in it, a decision not accepted) the page is then marked as
    judged, so ``needs_share_pass`` does not read it again every minute."""
    if row.shared_body != text or (asked and row.share_updated_at is None):
        row.shared_body = text
        row.share_updated_at = now


def _needs_share_pass(row: KbPage) -> bool:
    """A page read before sharing existed, marked shared, never judged: it
    is read once more even though the KB did not change it."""
    return (
        row.share_updated_at is None
        and row.front_matter is not None
        and share.requested(row.front_matter)
    )


def _metadata_only(row: KbPage, meta: PageMeta, project_id: str | None, now: datetime) -> None:
    """Update a row whose body Beacon does not read."""
    unlinked = row.project_id != project_id
    if (
        not unlinked
        and row.last_modified == meta.last_modified
        and row.size == meta.size
        and row.deleted_at is None
    ):
        return
    row.project_id = project_id
    row.last_modified = meta.last_modified
    row.size = meta.size
    row.deleted_at = None
    row.seen_at = now
    if unlinked:
        # It left a project (or joined one as an owned page): what was read
        # of it belongs to the old link.
        row.title = row.front_matter = row.status = row.adr_number = None
        row.content_sha256 = None
        row.kind = "other"
        _set_shared(row, None, now)


async def _index_page(
    db: AsyncSession,
    kb: KnowledgeBase,
    row: KbPage | None,
    meta: PageMeta,
    linked: Linked,
    now: datetime,
    report: PollReport,
) -> KbPage | None:
    """Read one page of a linked project and store what it says. Returns
    the row (new or updated); None when the page could not be read."""
    try:
        page = await kb.read(meta.path)
    except KbError as exc:
        log.warning("KB poll: skipped %s: %s", meta.path, exc)
        return None
    if page is None:
        return None  # removed between the listing and the read
    report.read += 1
    kind = paths.kind_of(meta.path, linked.kb_path)
    try:
        front, body = frontmatter.split(page.text)
        broken = False
    except frontmatter.FrontMatterError as exc:
        log.warning("KB poll: %s has broken front matter (%s); indexed without it", meta.path, exc)
        front, body, broken = {}, page.text, True
    if row is None:
        row = KbPage(path=meta.path)
        db.add(row)
    row.project_id = linked.project_id
    row.title = frontmatter.title_of(front, body, meta.path)
    row.front_matter = None if broken else front
    row.kind = kind
    row.adr_number = paths.adr_number(meta.path, linked.kb_path)
    row.status = frontmatter.status_of(front, body) if kind == "adr" else None
    # The listing's value, not the page's header: the next poll compares
    # listing with listing.
    row.last_modified = meta.last_modified
    row.size = meta.size
    row.content_sha256 = hashlib.sha256(page.text.encode()).hexdigest()
    row.seen_at = now
    row.deleted_at = None
    asked = share.requested(front)
    shared = share.shared_text(front, body, kind=kind, status=row.status, broken=broken)
    if asked and shared is None:
        log.info("KB poll: %s is marked shared but its text is not kept", meta.path)
    _set_shared(row, shared, now, asked=asked)
    return row


async def poll(db: AsyncSession, kb: KnowledgeBase, *, now: datetime) -> PollReport:
    """One poll. Writes to ``db`` only; the caller commits."""
    report = PollReport()
    state = await sync_state(db)
    state.last_poll_at = now
    try:
        listing = await kb.list_pages()
    except KbError as exc:
        report.error = str(exc)[:500]
        state.last_error = report.error
        log.warning("KB poll failed: %s", report.error)
        await events.announce(db, events.SYNC)
        return report
    report.listed = len(listing)

    projects = await linked_projects(db)
    owner_of = {p.kb_path: p.project_id for p in projects}
    by_id = {p.project_id: p for p in projects}
    rows = {row.path: row for row in await db.scalars(select(KbPage))}

    for meta in listing:
        row = rows.get(meta.path)
        project_id = paths.owner(meta.path, owner_of)
        if project_id is None or paths.is_owned(meta.path):
            if row is None:
                db.add(
                    KbPage(
                        path=meta.path,
                        project_id=project_id,
                        kind="other",
                        last_modified=meta.last_modified,
                        size=meta.size,
                        seen_at=now,
                    )
                )
            else:
                _metadata_only(row, meta, project_id, now)
            continue
        if (
            row is not None
            and row.content_sha256 is not None
            and row.project_id == project_id
            and row.last_modified == meta.last_modified
            and row.deleted_at is None
            and not _needs_share_pass(row)
        ):
            continue  # unchanged: no read
        linked = by_id[project_id]
        # The first read after a page joins a project is its baseline: a
        # status seen for the first time is not a change.
        baseline = row is None or row.content_sha256 is None or row.project_id != project_id
        old_status = None if baseline or row is None else row.status
        indexed = await _index_page(db, kb, row, meta, linked, now, report)
        if indexed is None:
            continue
        rows[meta.path] = indexed
        new_status = indexed.status
        if indexed.kind == "adr" and old_status and new_status and old_status != new_status:
            report.transitions.append((meta.path, old_status, new_status))

    listed = {meta.path for meta in listing}
    for path, row in rows.items():
        if path not in listed and row.deleted_at is None:
            row.deleted_at = now
            _set_shared(row, None, now)
            report.deleted += 1

    for path, old, new in report.transitions:
        row = rows[path]
        if row.project_id is not None:
            await record_status_change(db, row, old, new, now)

    await _flag_owned_conflicts(db, listing, now, report)

    state.last_ok_at = now
    state.last_error = None
    state.pages_total = len(listing)
    await db.flush()
    state.pages_indexed = int(
        await db.scalar(
            select(func.count()).where(
                KbPage.project_id.is_not(None),
                KbPage.content_sha256.is_not(None),
                KbPage.deleted_at.is_(None),
            )
        )
        or 0
    )
    await events.announce(db, events.SYNC)
    return report


async def _flag_owned_conflicts(
    db: AsyncSession, listing: list[PageMeta], now: datetime, report: PollReport
) -> None:
    """A page Beacon wrote whose listed lastModified moved: a human edited
    or deleted it. Equality only: a clock jump costs one false alarm (one
    click in the panel), never a lost edit."""
    listed = {meta.path: meta.last_modified for meta in listing}
    owned = await db.scalars(
        select(KbWrite).where(KbWrite.state == "ok", KbWrite.recorded_last_modified.is_not(None))
    )
    for write in owned:
        current = listed.get(write.path)
        if current == write.recorded_last_modified:
            continue
        reason = "deleted outside Beacon" if current is None else "edited outside Beacon"
        await writes.mark_conflict(db, write, reason, now, actor=writes.POLLER)
        report.conflicts.append(write.path)


def kb_subject(path: str) -> str:
    """The ledger subject of an ADR Beacon did not create: ``kb:<path>``."""
    return ("kb:" + _SUBJECT_UNSAFE.sub("-", path))[:200]


async def record_status_change(
    db: AsyncSession, page: KbPage, old: str, new: str, now: datetime
) -> append.Appended | None:
    """Append a ledger ``decision`` when an ADR left force in the KB.

    ``match`` compares the ``(old, new)`` pair against patterns: the first
    case that fits runs. ``"superseded" | "rejected" as ending`` matches
    either string and names it; the ``if`` guard adds a condition.
    """
    match (old, new):
        case (_, "superseded" | "rejected" as ending) if old != ending:
            return await _append_ending(db, page, old, ending, now)
        case _:
            # To accepted, proposed, or anything else: the KB page is the
            # truth for those, and agents see it as project knowledge.
            return None


async def _append_ending(
    db: AsyncSession, page: KbPage, old: str, ending: str, now: datetime
) -> append.Appended:
    assert page.project_id is not None
    request = await db.scalar(select(KbAdrRequest).where(KbAdrRequest.kb_ref == page.path))
    subject = request.subject if request is not None else kb_subject(page.path)
    current = await db.get(LedgerCurrent, (page.project_id, subject))
    # The page title is the decision's summary: the entry that records its end
    # is as visible as the decision was. A page Beacon did not create was
    # written in the KB, which is shared by design.
    visibility = "shared"
    if request is not None:
        visibility = (
            await db.scalar(
                select(LedgerEntry.visibility).where(
                    LedgerEntry.project_id == page.project_id, LedgerEntry.id == request.entry_id
                )
            )
            or "shared"
        )
    supersedes = []
    if current is not None and current.accepted_entry_id is not None:
        supersedes.append(current.accepted_entry_id)
    title = clean(page.title or page.path, 150)
    result = await append.append_system(
        db,
        page.project_id,
        type="decision",
        subject=subject,
        status=ending,
        summary=f"{title}: {ending} in the knowledge base (was {clean(old, 20)})",
        body=[{"kind": "data", "data": {"kb": page.path, "from": old, "to": ending}}],
        supersedes=supersedes,
        visibility=visibility,
        source=KB_SOURCE,
        # The owner writes decisions down in the KB, but so can anything else
        # with write access to it (an Obsidian vault, a SilverBullet space):
        # an edit there is not proof of a click in the panel, so it gets its
        # own trust level instead of "human".
        trust="kb",
        actor_kind="orchestrator",
        now=now,
    )
    if current is not None:
        # The decision is no longer in force: agents' digests stop listing
        # it among the current ones. The entry above records why.
        current.accepted_seq = None
        current.accepted_entry_id = None
        current.updated_at = now
    return result
