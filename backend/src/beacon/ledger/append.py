"""The append transaction: how an entry gets its ``seq``.

``append_entry`` (agents and the panel) and ``append_system`` (the worker,
the KB link) both end in ``_append``, which, inside the caller's
transaction:

1. locks the project's counter row (``SELECT ... FOR UPDATE``). From here
   until commit, no other append to this project can run;
2. looks the ``id`` up. The same id from the same source is a retry: the
   stored entry is returned with ``duplicate=True``. The same id from a
   different source is a 409. This check-then-insert is race-free only
   because of the lock in step 1;
3. inserts the row at ``seq = next_seq`` (``status`` entries go to the
   short-lived ``ephemeral`` table) and moves the counter on;
4. updates the compacted view (``ledger_current``) and, for a retraction,
   ``ledger_retracted``;
5. queues the ``ledger`` notification, which Postgres sends on commit.

Any failure rolls all of it back, the counter included, so ``seq`` stays
**gap-free and in commit order**, which a Postgres ``SEQUENCE`` is not
(a sequence hands out numbers that a rolled-back transaction then never
uses, and a later number can commit first). A reader that asks for
``seq > cursor`` therefore never skips an entry that commits late.

Nothing here commits: the caller owns the transaction (an HTTP route, an MCP
tool, a worker job).
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import secret_scan
from beacon.auth.principals import Principal
from beacon.config import Settings
from beacon.errors import Conflict, Forbidden, TooManyRequests, Unprocessable
from beacon.ledger import events, partitions, queries
from beacon.ledger.schema import DECIDABLE, EntryIn, body_json, entry_texts, new_ulid
from beacon.models import (
    AgentSession,
    EphemeralEntry,
    LedgerCounter,
    LedgerCurrent,
    LedgerEntry,
    LedgerRetracted,
    Project,
)

SHORT_LIVED_TYPES = frozenset(["status"])
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class Provenance:
    """Who wrote an entry, as the server knows it. Never from the client."""

    actor_kind: str
    source: str
    trust: str
    machine_id: str | None = None
    machine: str | None = None
    session_id: str | None = None
    agent: str | None = None


@dataclass(frozen=True)
class Appended:
    entry: queries.Entry
    # True: this id was stored before (a retry); nothing new was written.
    duplicate: bool


def now_utc() -> datetime:
    return datetime.now(UTC)


async def provenance_for(db: AsyncSession, principal: Principal) -> Provenance:
    """The provenance a principal's entries carry.

    * a session: ``trust=agent``, its machine and tool, and a source that
      names exactly that session;
    * the panel user: ``trust=human``.

    Anything else (a bare machine token, an internal actor) cannot append
    through this path.
    """
    if principal.kind == "session" and principal.session_id is not None:
        tool = await db.scalar(
            select(AgentSession.tool).where(AgentSession.session_id == principal.session_id)
        )
        return Provenance(
            actor_kind="session",
            source=f"beacon://machines/{principal.machine_id}/sessions/{principal.session_id}",
            trust="agent",
            machine_id=principal.machine_id,
            machine=principal.machine_name,
            session_id=principal.session_id,
            agent=tool,
        )
    if principal.kind == "human":
        return Provenance(actor_kind="human", source="beacon://panel", trust="human")
    raise Forbidden("only a session or the panel user can write to the ledger")


def check_scope(principal: Principal, project: Project) -> None:
    """A session acts on its own project only (fail closed: a session with
    no project can act on none)."""
    if principal.kind == "human":
        return
    if principal.project_id is None:
        raise Forbidden("this session belongs to no Beacon project (map its repository first)")
    if principal.project_id != project.project_id:
        raise Forbidden("a session can use only its own project's ledger")


async def append_entry(
    db: AsyncSession,
    principal: Principal,
    project: Project,
    entry: EntryIn,
    *,
    settings: Settings,
    now: datetime | None = None,
) -> Appended:
    """Append a client's entry (an agent session or the panel user)."""
    check_scope(principal, project)
    if project.archived_at is not None:
        raise Conflict(f"project {project.slug!r} is archived; its ledger is read-only")
    # Before any lock or write: a refused secret consumes no seq and leaves
    # no trace (the value is not even logged).
    rule = secret_scan.scan(entry_texts(entry), secret_scan.ENTRY_RULES)
    if rule is not None:
        raise Unprocessable(
            f"the entry looks like it contains a secret (rule {rule.name!r}); "
            "remove it and send the entry again"
        )
    provenance = await provenance_for(db, principal)

    status = entry.status
    if entry.type in DECIDABLE:
        # Agents only ever propose. A human's entry keeps its status
        # (default: proposed, so it shows up in the queue like any other).
        status = (status or "proposed") if provenance.trust == "human" else "proposed"

    content: dict[str, Any] = {
        "id": entry.id,
        "type": entry.type,
        "subject": entry.subject,
        "status": status,
        "summary": entry.summary,
        "body": body_json(entry.body),
        "refs": entry.refs,
        "supersedes": entry.supersedes,
        "derived_from": entry.derived_from,
        "answers": entry.answers,
        "confidence": entry.confidence,
        "valid_from": entry.valid_from,
        "valid_until": entry.valid_until,
        "git_repo": entry.git.repo if entry.git else None,
        "git_branch": entry.git.branch if entry.git else None,
        "git_commit": entry.git.commit if entry.git else None,
        "visibility": entry.visibility,
        "model": entry.model,
    }
    return await _append(
        db,
        project.project_id,
        content,
        provenance,
        now=now or now_utc(),
        status_ttl_days=settings.ledger_status_ttl_days,
        rate_limit=settings.ledger_append_per_min if provenance.actor_kind == "session" else None,
    )


async def append_system(
    db: AsyncSession,
    project_id: str,
    *,
    type: str,
    summary: str,
    source: str,
    trust: str = "system",
    subject: str | None = None,
    status: str | None = None,
    body: list[dict[str, Any]] | None = None,
    supersedes: list[str] | None = None,
    derived_from: list[str] | None = None,
    covers_until_seq: int | None = None,
    visibility: str = "shared",
    entry_id: str | None = None,
    now: datetime | None = None,
    actor_kind: str = "system",
) -> Appended:
    """An entry Beacon writes itself: a checkpoint, or (PLAN-007) an ADR
    status change coming back from the knowledge base
    (``source="beacon://kb", trust="kb"``). Not secret-scanned or rate
    limited: the text is Beacon's own."""
    content: dict[str, Any] = {
        "id": entry_id or new_ulid(),
        "type": type,
        "subject": subject,
        "status": status,
        "summary": summary[:200],
        "body": body or [],
        "refs": [],
        "supersedes": supersedes or [],
        "derived_from": derived_from or [],
        "answers": None,
        "covers_until_seq": covers_until_seq,
        "visibility": visibility,
    }
    provenance = Provenance(actor_kind=actor_kind, source=source, trust=trust)
    return await _append(db, project_id, content, provenance, now=now or now_utc())


async def append_as(
    db: AsyncSession,
    principal: Principal,
    project_id: str,
    content: dict[str, Any],
    *,
    now: datetime | None = None,
) -> Appended:
    """An entry written on behalf of ``principal`` by Beacon's own code (an
    acceptance, a rejection, a retraction): content is built by the caller,
    provenance still comes from the principal."""
    provenance = await provenance_for(db, principal)
    content = {"id": new_ulid(), "visibility": "shared", **content}
    return await _append(db, project_id, content, provenance, now=now or now_utc())


async def lock_counter(db: AsyncSession, project_id: str) -> int:
    """Take the project's counter lock until the transaction ends; returns the next seq.

    Everything that must be decided "one at a time per project" (allocating a
    seq, giving a proposal its single verdict) starts here.
    """
    lock = select(LedgerCounter.next_seq).where(LedgerCounter.project_id == project_id)
    next_seq = await db.scalar(lock.with_for_update())
    if next_seq is None:
        # A project from before the ledger, or created while the listener
        # was not loaded: create its partitions now, in this transaction.
        await partitions.ensure_project_partitions(db, project_id)
        next_seq = await db.scalar(lock.with_for_update())
    assert next_seq is not None
    return next_seq


async def _recent_appends(
    db: AsyncSession, project_id: str, session_id: str, since: datetime
) -> int:
    value = await db.scalar(
        text(
            "SELECT (SELECT count(*) FROM ledger WHERE project_id = :pid AND session_id = :sid "
            "AND recorded_at > :since) + (SELECT count(*) FROM ephemeral WHERE project_id = :pid "
            "AND session_id = :sid AND recorded_at > :since)"
        ),
        {"pid": project_id, "sid": session_id, "since": since},
    )
    return int(value or 0)


async def _append(
    db: AsyncSession,
    project_id: str,
    content: dict[str, Any],
    provenance: Provenance,
    *,
    now: datetime,
    status_ttl_days: int = 7,
    rate_limit: int | None = None,
) -> Appended:
    seq = await lock_counter(db, project_id)

    # now=EPOCH: an expired status entry still owns its id.
    existing = await queries.get_entry(db, project_id, content["id"], now=EPOCH)
    if existing is not None:
        if existing.source == provenance.source:
            return Appended(entry=existing, duplicate=True)
        raise Conflict(f"entry id {content['id']} is already used by another source")

    if rate_limit is not None and provenance.session_id is not None:
        recent = await _recent_appends(
            db, project_id, provenance.session_id, now - timedelta(minutes=1)
        )
        if recent >= rate_limit:
            raise TooManyRequests(f"over {rate_limit} ledger entries a minute; slow down")

    values: dict[str, Any] = {
        # The columns' own defaults, spelled out so the Entry returned below
        # matches what the database stores.
        "body": [],
        "refs": [],
        "supersedes": [],
        "derived_from": [],
        **content,
        "project_id": project_id,
        "seq": seq,
        "trust": provenance.trust,
        "source": provenance.source,
        "actor_kind": provenance.actor_kind,
        "machine_id": provenance.machine_id,
        "machine": provenance.machine,
        "session_id": provenance.session_id,
        "agent": provenance.agent,
        "recorded_at": now,
    }
    row: LedgerEntry | EphemeralEntry
    if values["type"] in SHORT_LIVED_TYPES:
        row = EphemeralEntry(**values, expires_at=now + timedelta(days=status_ttl_days))
    else:
        row = LedgerEntry(**values)
    db.add(row)
    await db.execute(
        text("UPDATE ledger_counters SET next_seq = :next WHERE project_id = :pid"),
        {"next": seq + 1, "pid": project_id},
    )
    await db.flush()

    event = events.APPENDED
    if values["type"] == "retraction":
        await _apply_retraction(db, project_id, values, now)
        event = events.RETRACTED
    elif values["subject"] is not None and values["type"] not in SHORT_LIVED_TYPES:
        event = await _update_current(db, project_id, values, now) or event
    await events.announce(db, project_id, seq, event)

    entry = queries.Entry.from_row(
        {**{name: values.get(name) for name in queries.ENTRY_COLUMNS}, "expires_at": None}
    )
    return Appended(entry=entry, duplicate=False)


async def _seq_of(db: AsyncSession, project_id: str, entry_ids: list[str]) -> dict[str, int]:
    if not entry_ids:
        return {}
    rows = await db.execute(
        select(LedgerEntry.id, LedgerEntry.seq).where(
            LedgerEntry.project_id == project_id, LedgerEntry.id.in_(entry_ids)
        )
    )
    return {entry_id: seq for entry_id, seq in rows}


async def _update_current(
    db: AsyncSession, project_id: str, values: dict[str, Any], now: datetime
) -> str | None:
    """Move the subject's row of the compacted view; returns a more specific
    event name when a decision was accepted or rejected."""
    current = await db.get(LedgerCurrent, (project_id, values["subject"]))
    if current is None:
        current = LedgerCurrent(project_id=project_id, subject=values["subject"])
        db.add(current)
    seq: int = values["seq"]
    current.latest_seq = seq
    current.latest_type = values["type"]
    current.updated_at = now
    if values["type"] not in DECIDABLE:
        return None

    status = values["status"]
    superseded = set((await _seq_of(db, project_id, values["supersedes"])).values())
    if status == "proposed":
        # The newest proposal is the one waiting for review.
        current.pending_seq = seq
        return None
    if status == "accepted":
        current.accepted_seq = seq
        current.accepted_entry_id = values["id"]
        # An acceptance clears the pending proposal it supersedes (or any
        # pending one, when a human decided without superseding anything).
        if not superseded or current.pending_seq in superseded:
            current.pending_seq = None
        return events.DECISION_ACCEPTED
    if status == "rejected":
        if current.pending_seq in superseded:
            current.pending_seq = None
        return events.DECISION_REJECTED
    return None


async def _apply_retraction(
    db: AsyncSession, project_id: str, values: dict[str, Any], now: datetime
) -> None:
    """A retraction withdraws the entries it supersedes. If one of them is a
    subject's accepted decision or pending proposal, that slot is cleared."""
    targets: list[str] = values["supersedes"]
    seqs = await _seq_of(db, project_id, targets)
    for entry_id in targets:
        # ON CONFLICT DO NOTHING: retracting twice keeps the first record.
        await db.execute(
            insert(LedgerRetracted)
            .values(
                project_id=project_id,
                entry_id=entry_id,
                retraction_seq=values["seq"],
                by_actor_kind=values["actor_kind"],
            )
            .on_conflict_do_nothing()
        )
    rows = await db.scalars(
        select(LedgerCurrent).where(
            LedgerCurrent.project_id == project_id,
            or_(
                LedgerCurrent.accepted_entry_id.in_(targets),
                LedgerCurrent.pending_seq.in_(list(seqs.values())),
            ),
        )
    )
    for current in rows:
        changed = False
        if current.accepted_entry_id in targets:
            current.accepted_seq = None
            current.accepted_entry_id = None
            changed = True
        if current.pending_seq is not None and current.pending_seq in seqs.values():
            current.pending_seq = None
            changed = True
        if changed:
            current.updated_at = now


async def set_kb_ref(db: AsyncSession, project_id: str, subject: str, kb_ref: str | None) -> bool:
    """Record where a subject's accepted decision lives in the knowledge base
    (for PLAN-007). False when the subject has no row."""
    current = await db.get(LedgerCurrent, (project_id, subject))
    if current is None:
        return False
    current.kb_ref = kb_ref
    current.updated_at = now_utc()
    await events.announce(db, project_id, current.latest_seq, events.KB_REF)
    return True
