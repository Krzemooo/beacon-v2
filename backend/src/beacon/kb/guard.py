"""The write guard: how Beacon rewrites a page it owns without ever
overwriting a human's edit.

The KB has no locking, ETag or If-Match, so the guard keeps its own
baseline per page in ``kb_writes``: the ``X-Last-Modified`` it read back
after its last write, and the SHA-256 of the bytes it wrote. For every
write (the server-side twin of a careful human's read -> modify -> write):

1. **Only Beacon's folder.** The page must be inside some project's
   ``80-Agents/``; anything else is a programming error.
2. **State.** A page in ``conflict``, ``detached`` or ``frozen`` state is
   not touched (a human resolves conflicts; frozen logs are final).
3. **Secret scan** of the whole page (the backstop; entries were already
   scanned one by one). A hit refuses the write, audited ``refused``.
4. **Read the live page** (a ``GET``: SilverBullet answers ``HEAD`` with
   405).

   * missing, and Beacon expects none -> create it;
   * missing, but Beacon wrote it before -> conflict (someone deleted it);
   * present, but Beacon expects none -> conflict (a page Beacon did not
     write is in the way);
   * present with another ``lastModified`` -> conflict (someone edited it).
5. **Unchanged** content (same SHA-256 as last time) -> nothing is written
   and nothing audited: an idle project causes no KB traffic beyond the
   read.
6. **Write, then read back**: the adapter compares the bytes; a mismatch
   means a human wrote in the same instant -> conflict, never a second try.
   Before the PUT the digest of the text is committed as ``attempt_sha256``.
   If the read-back itself fails (the PUT may have landed), the row goes to
   ``error``; the next cycle takes over a page that holds exactly the attempted
   bytes (or the bytes it is about to write) as its own, then writes the new
   text on top, instead of calling it a foreign edit.

A conflict stops further writes to that page (``state=conflict``), adds an
audit row with ``outcome=refused`` and a ``kb`` ``conflict`` event, which
the panel shows with Overwrite / Detach buttons.
"""

import hashlib
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import audit, secret_scan
from beacon.kb import events, paths, writes
from beacon.kb.base import KbConflict, KbError, KnowledgeBase, Page
from beacon.models import KbWrite

Outcome = Literal["created", "replaced", "unchanged", "skipped", "conflict", "refused", "error"]
# States in which the guard does not touch a page at all.
HANDS_OFF = frozenset(["conflict", "detached", "frozen"])


@dataclass(frozen=True)
class GuardResult:
    outcome: Outcome
    detail: str | None = None
    write: KbWrite | None = None


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def owned_row(db: AsyncSession, path: str) -> KbWrite | None:
    # FOR UPDATE: two writer runs (two workers) never race on one page.
    return await db.scalar(select(KbWrite).where(KbWrite.path == path).with_for_update())


async def write_owned_page(
    db: AsyncSession,
    kb: KnowledgeBase,
    *,
    project_id: str,
    path: str,
    kind: str,
    text: str,
    now: datetime,
    day: date | None = None,
    withheld: int = 0,
) -> GuardResult:
    """Write ``text`` to the Beacon-owned page ``path`` if, and only if,
    nobody else changed it since Beacon's last write. The caller commits,
    except that the guard commits once itself, right before a PUT (see
    ``_write_ahead``)."""
    if not paths.is_owned(path):
        raise ValueError(f"{path} is not inside an {paths.OWNED_FOLDER}/ folder")
    row = await owned_row(db, path)
    if row is not None and row.state in HANDS_OFF:
        return GuardResult("skipped", row.state, row)
    if row is None:
        row = KbWrite(
            path=path, project_id=project_id, kind=kind, day=day, state="ok", withheld_count=0
        )
        db.add(row)
        await db.flush()
    row.withheld_count = withheld

    rule = secret_scan.scan([text])
    if rule is not None:
        reason = f"the page matched the secret rule {rule.name!r}"
        row.last_error = reason
        audit.record(
            db,
            writes.WRITER,
            writes.WRITE,
            target=path,
            payload={"refused": reason},
            outcome="refused",
        )
        return GuardResult("refused", reason, row)

    data = text.encode()
    digest = sha256(data)
    try:
        page = await kb.read(path)
        if page is not None and _is_our_unconfirmed_write(row, page, digest):
            # The interrupted write landed: its bytes and last-modified are the
            # baseline now. If they already are the new text, the unchanged branch
            # below finishes; if not, the replace below builds on this baseline.
            await _record_written(db, row, page.last_modified, sha256(page.text.encode()), now)
        if page is None:
            if row.recorded_last_modified is not None:
                return await _conflict(db, row, "deleted outside Beacon", now)
            await _write_ahead(db, row, digest)
            stamp = await kb.create(path, text)
            outcome: Outcome = "created"
        else:
            if row.recorded_last_modified is None:
                return await _conflict(db, row, "a page Beacon did not write is in the way", now)
            if page.last_modified != row.recorded_last_modified:
                return await _conflict(db, row, "edited outside Beacon", now)
            if row.content_sha256 == digest:
                # Nothing is pending: the page is exactly Beacon's last write.
                row.state, row.last_error, row.attempt_sha256 = "ok", None, None
                return GuardResult("unchanged", None, row)
            await _write_ahead(db, row, digest)
            stamp = await kb.replace(path, text, row.recorded_last_modified)
            outcome = "replaced"
    except KbConflict as exc:
        return await _conflict(db, row, str(exc), now)
    except KbError as exc:
        # The KB is down or answered oddly: try again next cycle.
        row.state = "error"
        row.last_error = str(exc)[:500]
        audit.record(
            db,
            writes.WRITER,
            writes.WRITE,
            target=path,
            payload={"error": row.last_error},
            outcome="error",
        )
        return GuardResult("error", row.last_error, row)

    await _record_written(db, row, stamp, digest, now)
    return GuardResult(outcome, None, row)


def _is_our_unconfirmed_write(row: KbWrite, page: Page, digest: str) -> bool:
    """True when an earlier write of ours may have landed unconfirmed and the
    page holds exactly its bytes (or the bytes we are about to write).

    The KB can take our PUT and then fail the read-back (a timeout) or the
    process can die in between, so the row kept its old baseline although the
    page is ours. The attempt marker (``attempt_sha256``, committed before the
    PUT) lets us recognise those bytes even when the text to write now has
    moved on. A page with any other bytes was edited by a human. A human who
    typed byte-for-byte the same text loses nothing by being treated as us.
    """
    if row.state != "error" and row.attempt_sha256 is None:
        return False
    live = sha256(page.text.encode())
    return live == digest or live == row.attempt_sha256


async def _write_ahead(db: AsyncSession, row: KbWrite, digest: str) -> None:
    """Record, and commit, the digest of the text about to be sent to the KB.

    A deliberate exception to "services never commit" (like the writer's
    per-page commit): the PUT cannot be rolled back with the database, so the
    marker must be durable before it, or a crash right after the PUT leaves a
    page nobody can tell is ours. The commit also keeps the row's other
    pending changes. Committing releases the row lock; take it again so no
    second writer races on this page while the PUT is in flight.
    """
    row.attempt_sha256 = digest
    await db.commit()
    await db.refresh(row, with_for_update=True)


async def _record_written(
    db: AsyncSession, row: KbWrite, stamp: int, digest: str, now: datetime
) -> None:
    """The page now holds ``digest`` with last-modified ``stamp``: the new baseline."""
    row.recorded_last_modified = stamp
    row.content_sha256 = digest
    row.written_at = now
    row.state = "ok"
    row.last_error = None
    row.conflict_at = None
    row.attempt_sha256 = None
    audit.record(db, writes.WRITER, writes.WRITE, target=row.path, payload_sha256=digest)
    await events.announce(db, events.WRITTEN, project_id=row.project_id, path=row.path)


async def _conflict(db: AsyncSession, row: KbWrite, reason: str, now: datetime) -> GuardResult:
    await writes.mark_conflict(db, row, reason, now)
    row.attempt_sha256 = None  # the page is a human's now, not a pending write of ours
    return GuardResult("conflict", reason, row)
