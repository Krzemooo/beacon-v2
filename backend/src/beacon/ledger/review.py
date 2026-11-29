"""Human decisions about the ledger: the review queue and quarantine.

**Agents never write truth.** A decision an agent logs is a *proposal*; it
becomes a current decision only when the panel user accepts it here. Every
action is itself an append (the log stays append-only) plus an audit row:

* **accept**: appends a copy with ``status=accepted``, ``trust=human`` and
  ``supersedes=[proposal]``; the compacted view moves ``accepted_seq`` and
  clears the pending slot; the ``decision_accepted`` event fires (the KB
  link listens for it).
* **reject**: appends ``status=rejected`` superseding the proposal.
* **retract**: appends a ``retraction``; the entry stays stored but is
  hidden from agents. The panel user may retract anything; a session only
  its own non-decision entries (a decision is withdrawn by a human).
* **quarantine**: hides every entry of one machine or session, at once and
  for every reader but the panel, until lifted. Nothing is deleted.

**Acceptance listeners.** Other packages react to an acceptance inside the
same transaction (the KB link queues the ADR page): ``@on_accepted`` registers
``async def listener(db, project, accepted_entry)``. A listener that raises
rolls the acceptance back, so listeners only record work for later; they
never call the network.

``LedgerAction`` is an ``enum.StrEnum``: each member *is* a ``str`` (so it
can be passed wherever the audit log expects one, and compares equal to
``"ledger.accept"``), but the set of actions is closed and typo-proof.
"""

import re
import secrets as random_ids
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import audit, secret_scan
from beacon.auth.principals import Principal
from beacon.errors import Conflict, Forbidden, Invalid, NotFound, Unprocessable
from beacon.ledger import append, events, queries
from beacon.ledger.append import Appended
from beacon.ledger.schema import DECIDABLE, MAX_SUMMARY
from beacon.models import LedgerQuarantine, Project

MAX_REASON = 500

AcceptListener = Callable[[AsyncSession, Project, queries.Entry], Awaitable[None]]
_accept_listeners: list[AcceptListener] = []


def on_accepted(listener: AcceptListener) -> AcceptListener:
    """Register a function to run (in the same transaction) whenever the
    panel user accepts a decision or convention."""
    _accept_listeners.append(listener)
    return listener


class LedgerAction(StrEnum):
    ACCEPT = "ledger.accept"
    REJECT = "ledger.reject"
    RETRACT = "ledger.retract"
    QUARANTINE = "ledger.quarantine"
    LIFT = "ledger.quarantine_lift"


def _now() -> datetime:
    return datetime.now(UTC)


def _one_line(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _require_human(actor: Principal) -> None:
    if actor.kind != "human":
        raise Forbidden("only the panel user can decide about the ledger")


async def _entry(db: AsyncSession, project: Project, entry_id: str) -> queries.Entry:
    entry = await queries.get_entry(
        db, project.project_id, entry_id.strip().upper(), now=_now(), include_hidden=True
    )
    if entry is None:
        raise NotFound(f"no entry {entry_id!r} in {project.slug!r}")
    return entry


async def _decide(
    db: AsyncSession,
    actor: Principal,
    project: Project,
    entry_id: str,
    reason: str | None,
    *,
    status: str,
    action: LedgerAction,
) -> Appended:
    _require_human(actor)
    # The counter lock first, then everything the decision depends on is read:
    # a state read before the lock can be stale by the time it is granted (a
    # retraction that was holding it, say). It also makes "look for an existing
    # verdict" safe: two requests that both saw "no verdict yet" would
    # otherwise both append one (and an accepted copy queues an ADR page).
    next_seq = await append.lock_counter(db, project.project_id)
    proposal = await _entry(db, project, entry_id)
    if proposal.type not in DECIDABLE or proposal.status != "proposed":
        raise Conflict(f"#{proposal.seq} is not a proposed decision or convention")
    if proposal.retracted:
        raise Conflict(f"#{proposal.seq} was retracted")
    # An append-only row cannot say "decided", so look for the verdict entry
    # that supersedes it.
    if await queries.verdicts(
        db,
        project.project_id,
        [proposal.id],
        audience=None,
        up_to_seq=next_seq,
        include_hidden=True,
    ):
        raise Conflict(f"#{proposal.seq} was already decided")
    result = await append.append_as(
        db,
        actor,
        project.project_id,
        {
            "type": proposal.type,
            "subject": proposal.subject,
            "status": status,
            "summary": proposal.summary,
            "body": proposal.body,
            "supersedes": [proposal.id],
            "derived_from": [proposal.id],
            "confidence": proposal.confidence,
            "visibility": proposal.visibility,
        },
    )
    audit.record(
        db,
        actor,
        action,
        target=f"{project.project_id}:{proposal.id}",
        payload={"proposal": proposal.id, "entry": result.entry.id, "reason": _one_line(reason)},
    )
    if status == "accepted":
        for listener in _accept_listeners:
            await listener(db, project, result.entry)
    return result


async def accept(
    db: AsyncSession, actor: Principal, project: Project, entry_id: str, reason: str | None = None
) -> Appended:
    return await _decide(
        db, actor, project, entry_id, reason, status="accepted", action=LedgerAction.ACCEPT
    )


async def reject(
    db: AsyncSession, actor: Principal, project: Project, entry_id: str, reason: str | None = None
) -> Appended:
    return await _decide(
        db, actor, project, entry_id, reason, status="rejected", action=LedgerAction.REJECT
    )


async def retract(
    db: AsyncSession, actor: Principal, project: Project, entry_id: str, reason: str | None = None
) -> Appended:
    append.check_scope(actor, project)
    target = await _entry(db, project, entry_id)
    if actor.kind != "human":
        if target.session_id is None or target.session_id != actor.session_id:
            raise Forbidden("a session can retract only its own entries")
        if target.type in DECIDABLE:
            raise Forbidden("decisions and conventions are retracted by a human, in the panel")
    if target.type == "retraction":
        raise Conflict("a retraction cannot be retracted; write a new entry instead")
    if target.retracted:
        raise Conflict(f"#{target.seq} is already retracted")
    reason = _one_line(reason)[:MAX_REASON]
    # The reason becomes part of an entry, so it passes the same scanner.
    rule = secret_scan.scan([reason], secret_scan.ENTRY_RULES)
    if rule is not None:
        raise Unprocessable(f"the reason looks like it contains a secret (rule {rule.name!r})")
    summary = f"Retracted #{target.seq}" + (f": {reason}" if reason else "")
    result = await append.append_as(
        db,
        actor,
        project.project_id,
        {
            "type": "retraction",
            "summary": summary[:MAX_SUMMARY],
            "supersedes": [target.id],
            "visibility": target.visibility,
        },
    )
    audit.record(
        db,
        actor,
        LedgerAction.RETRACT,
        target=f"{project.project_id}:{target.id}",
        payload={"entry": target.id, "retraction": result.entry.id, "reason": reason},
    )
    return result


async def quarantine(
    db: AsyncSession,
    actor: Principal,
    *,
    project: Project | None,
    source_kind: str,
    source_id: str,
    reason: str,
) -> LedgerQuarantine:
    """Hide a machine's or a session's entries (in one project, or in all)."""
    _require_human(actor)
    if source_kind not in ("machine", "session"):
        raise Invalid("source_kind is 'machine' or 'session'")
    project_id = project.project_id if project is not None else None
    live = await db.scalar(
        select(LedgerQuarantine.quarantine_id).where(
            LedgerQuarantine.project_id.is_not_distinct_from(project_id),
            LedgerQuarantine.source_kind == source_kind,
            LedgerQuarantine.source_id == source_id,
            LedgerQuarantine.lifted_at.is_(None),
        )
    )
    if live is not None:
        raise Conflict("that source is already quarantined there")
    row = LedgerQuarantine(
        quarantine_id=random_ids.token_hex(8),
        project_id=project_id,
        source_kind=source_kind,
        source_id=source_id,
        reason=_one_line(reason)[:MAX_REASON],
        created_at=_now(),
    )
    db.add(row)
    await db.flush()
    audit.record(
        db,
        actor,
        LedgerAction.QUARANTINE,
        target=row.quarantine_id,
        payload={"project_id": project_id, "source_kind": source_kind, "source_id": source_id},
    )
    await events.announce(db, project_id, None, events.QUARANTINE)
    return row


async def lift(db: AsyncSession, actor: Principal, quarantine_id: str) -> LedgerQuarantine:
    _require_human(actor)
    row = await db.get(LedgerQuarantine, quarantine_id)
    if row is None:
        raise NotFound(f"no quarantine {quarantine_id!r}")
    if row.lifted_at is not None:
        raise Conflict("that quarantine was already lifted")
    row.lifted_at = _now()
    audit.record(db, actor, LedgerAction.LIFT, target=row.quarantine_id)
    await events.announce(db, row.project_id, None, events.QUARANTINE)
    return row
