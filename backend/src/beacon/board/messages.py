"""The operator's replies to a session: directives of kind ``operator_message``.

A human types a reply on a session's page in the panel. It waits in the
outbox until the session's next hook that can carry it (``SessionStart``,
``Stop``, ``UserPromptSubmit``), exactly like a task brief, and reaches the
session's context framed as that person's message and no more
(``directives.render``). It belongs to no task: ``task_id`` and
``assignment_id`` are NULL, and every task cleanup filters by kind or lease,
so none of them touches a reply.

Where a reply differs from a brief, and why:

* **Refused, not dropped, when directives are off** (409). Assigning a task
  reads the same with or without a brief; a reply that silently went nowhere
  would tell the operator it was sent.
* **Refused for a session Beacon cannot answer** (409): a tool without a hook
  renderer would never receive it.
* **Secrets are refused** (422, naming the rule), with the outbound rules:
  the text goes straight into an agent's context and from there to its
  model provider, so it is text leaving Beacon.
* **At most ``MAX_PENDING`` waiting per session** (409). Each reply needs a
  hook of its own, so a longer queue would only deliver ever older replies;
  the cap also keeps every waiting reply in the list the panel shows.

Like the board service, nothing here commits. Each write adds one audit row,
which names the message but never holds its text (audit rows outlive it),
and a ``session_message`` notification so open panels re-read the list.
"""

from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from sqlalchemy import ColumnElement, and_, case, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import audit, secret_scan
from beacon.auth.principals import SYSTEM, Principal
from beacon.board import directives
from beacon.clock import utcnow
from beacon.config import Settings
from beacon.domain.directives import (
    MAX_MESSAGE_CHARS,
    DirectiveKind,
    clean_message_text,
    message_status,
)
from beacon.errors import Conflict, Forbidden, NotFound, Unprocessable
from beacon.hookout.render import can_answer
from beacon.models import AgentSession, Directive
from beacon.realtime.bus import notify

MAX_PENDING = 20
# The panel's list of a session's replies; every pending one is always in it.
LIST_LIMIT = 50
# How many waiting reply ids a session's reporter is told about. It only
# needs to know that one is waiting; the ids let it wake a session once per reply.
WAITING_LIMIT = 10

_KIND = DirectiveKind.OPERATOR_MESSAGE.value

# Annotated[type, ...] attaches validation to a type: bounds first, then the
# cleaning (a raised ValueError becomes a 422 naming the field).
MessageText = Annotated[
    str,
    Field(min_length=1, max_length=MAX_MESSAGE_CHARS),
    AfterValidator(clean_message_text),
]


class SessionMessageIn(BaseModel):
    """A reply to a session. Also the body of ``POST /api/sessions/{id}/messages``."""

    model_config = ConfigDict(extra="forbid")

    text: MessageText


def _pending(now: datetime) -> ColumnElement[bool]:
    return and_(
        Directive.delivered_at.is_(None),
        Directive.cancelled_at.is_(None),
        Directive.expires_at > now,
    )


async def _announce(db: AsyncSession, message: Directive) -> None:
    """Tell open panels a session's replies changed, once the transaction
    commits. Ids only: the panel re-reads the list."""
    await notify(
        db,
        "session_message",
        {"session_id": message.session_id, "message_id": message.directive_id},
    )


async def _session(db: AsyncSession, session_id: str) -> AgentSession:
    session = await db.get(AgentSession, session_id)
    if session is None:
        raise NotFound(f"no session {session_id!r}")
    return session


def _check_human(actor: Principal) -> None:
    if actor.kind != "human":
        raise Forbidden("only a human can reply to a session")


async def send(
    db: AsyncSession,
    actor: Principal,
    session_id: str,
    message: SessionMessageIn,
    *,
    settings: Settings,
) -> Directive:
    """Queue the operator's reply for the session's next carrying hook.

    Raises:
        NotFound: no such session.
        Conflict: directives are off, the session's tool cannot be answered,
            or too many replies are already waiting.
        Unprocessable: the text looks like it holds a secret.
    """
    _check_human(actor)
    session = await _session(db, session_id)
    if not can_answer(session.tool, "Stop"):
        raise Conflict(f"Beacon cannot send text to a {session.tool!r} session")
    # Before any write: a refused secret leaves no trace (not even in a log).
    rule = secret_scan.scan([message.text], secret_scan.OUTBOUND_RULES)
    if rule is not None:
        raise Unprocessable(
            f"the message looks like it contains a secret (rule {rule.name!r}); "
            "remove it and send the message again"
        )
    now = utcnow()
    # Not locked: two replies sent at the same moment may pass one over the
    # cap, which costs nothing; the cap only keeps the queue short.
    waiting = await db.scalar(
        select(func.count())
        .select_from(Directive)
        .where(Directive.session_id == session_id, Directive.kind == _KIND, _pending(now))
    )
    if (waiting or 0) >= MAX_PENDING:
        raise Conflict(
            f"{MAX_PENDING} replies are already waiting for this session; "
            "cancel one or wait for the session's next hook"
        )
    queued = await directives.queue(
        db,
        actor,
        DirectiveKind.OPERATOR_MESSAGE,
        {"text": message.text},
        session_id=session_id,
        task_id=None,
        assignment_id=None,
        settings=settings,
        now=now,
    )
    if queued is None:
        # queue stores nothing while the switch is off.
        raise Conflict("replies to sessions are switched off (BEACON_DIRECTIVES_ENABLED)")
    audit.record(
        db, actor, "session.message", target=session_id, payload={"message_id": queued.directive_id}
    )
    await _announce(db, queued)
    return queued


async def recent(db: AsyncSession, session_id: str) -> list[Directive]:
    """The session's replies, newest first, at most ``LIST_LIMIT``.

    Pending replies are picked first and then sorted in with the rest, so a
    cap can only ever leave out finished ones (``MAX_PENDING`` is below it).
    """
    await _session(db, session_id)
    now = utcnow()
    rows = await db.scalars(
        select(Directive)
        .where(Directive.session_id == session_id, Directive.kind == _KIND)
        .order_by(
            case((_pending(now), 0), else_=1),
            Directive.created_at.desc(),
            Directive.directive_id.desc(),
        )
        .limit(LIST_LIMIT)
    )
    return sorted(rows, key=lambda row: (row.created_at, row.directive_id), reverse=True)


async def waiting(
    db: AsyncSession, session_id: str, *, machine: str, settings: Settings
) -> list[str]:
    """Ids of the session's replies still waiting for a hook, oldest first,
    at most ``WAITING_LIMIT``. A read only: nothing is claimed or recorded.

    The session's own reporter asks, to wake an idle session so its next
    hook carries the reply. The answer is empty for a session that is not
    on ``machine``, whether it is unknown or another machine's, so it never
    tells which one it is. It is empty while directives are off too: no hook
    would carry the reply, so waking the session would be pointless.
    """
    if not settings.directives_enabled:
        return []
    ids = await db.scalars(
        select(Directive.directive_id)
        .join(AgentSession, AgentSession.session_id == Directive.session_id)
        .where(
            Directive.session_id == session_id,
            AgentSession.machine == machine,
            Directive.kind == _KIND,
            _pending(utcnow()),
        )
        .order_by(Directive.created_at, Directive.directive_id)
        .limit(WAITING_LIMIT)
    )
    return list(ids)


async def cancel(db: AsyncSession, actor: Principal, session_id: str, message_id: str) -> Directive:
    """Withdraw a reply that is still pending.

    The conditional UPDATE decides, as the delivering claim does: of a
    cancel and a delivery at the same moment, exactly one changes the row.

    Raises:
        NotFound: no such reply on this session.
        Conflict: the reply was delivered, cancelled or expired already.
    """
    _check_human(actor)
    now = utcnow()
    mine = and_(
        Directive.directive_id == message_id,
        Directive.session_id == session_id,
        Directive.kind == _KIND,
    )
    cancelled = await db.scalar(
        update(Directive)
        .where(mine, _pending(now))
        .values(cancelled_at=now)
        .returning(Directive.directive_id)
    )
    row = await db.scalar(select(Directive).where(mine).execution_options(populate_existing=True))
    if row is None:
        raise NotFound(f"no message {message_id!r} on session {session_id!r}")
    if cancelled is None:
        status = message_status(
            delivered_at=row.delivered_at,
            cancelled_at=row.cancelled_at,
            expires_at=row.expires_at,
            now=now,
        )
        raise Conflict(f"only a pending message can be cancelled (this one is {status.value})")
    audit.record(
        db, actor, "session.message_cancel", target=session_id, payload={"message_id": message_id}
    )
    await _announce(db, row)
    return row


async def record_delivery(db: AsyncSession, message: Directive, event_id: str) -> None:
    """The audit row and the notification for a reply a hook just claimed."""
    audit.record(
        db,
        SYSTEM,
        "session.message_deliver",
        target=message.session_id,
        payload={"message_id": message.directive_id, "event_id": event_id},
    )
    await _announce(db, message)
