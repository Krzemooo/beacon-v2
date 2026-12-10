"""Dispatch: how an action gets to a machine's agent and its result back.

**Durable.** ``dispatch()`` writes an ``agent_actions`` row (``queued``) and,
in the same transaction, ``NOTIFY beacon_agent_dispatch``. Whichever app
process holds the machine's socket sends the row as an ``action`` frame
(``sent``). The agent acks (``accepted``) and later reports a result
(``succeeded`` / ``failed``; ``rejected`` when it refused before running).
Anything still undelivered at ``expires_at`` becomes ``expired`` and is
never sent: an action is run promptly or not at all.

**Redelivery.** On every agent (re)connect, and whenever this process's
listener reconnects, every open, unexpired action of the connected
machines is sent again. The agent answers a repeated ``action_id`` with
its stored result, so redelivery never runs anything twice.

**One machine only.** A row names its machine; it is only ever written to
that machine's socket, and an ack or result is only applied when the row
belongs to the machine whose socket it came in on. A dispatch for machine
A can never reach, or be answered by, machine B.

**No transaction waits on a socket.** An action is marked ``sent`` and
committed first, then written to the socket. If the write fails, the row
stays ``sent`` and goes out again on the agent's next connect.

``wait_result()`` lets a caller (the CLI) wait for the outcome by polling
the row. An action the chat queued (``proposal_id``) ends its proposal when
it becomes final, in the same transaction (``executor.finish_agent_action``).
"""

import asyncio
import logging
import uuid
from datetime import datetime, timedelta
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from beacon import audit
from beacon.agents import presence
from beacon.agents import protocol as proto
from beacon.agents.registry import Connection, Registry
from beacon.agents.wake import wake_for_action
from beacon.ai import executor
from beacon.auth.principals import SYSTEM, Principal
from beacon.clock import utcnow
from beacon.config import Settings
from beacon.domain.agents import OPEN_STATES, TERMINAL_STATES, AgentActionKind, AgentActionState
from beacon.errors import Conflict, Invalid, NotFound
from beacon.models import AgentAction, Machine
from beacon.realtime.bus import notify

log = logging.getLogger(__name__)

# An accepted action whose result never comes (the agent died mid-run) is
# given up on this long after it would have expired undelivered.
ACCEPTED_GRACE = timedelta(minutes=10)
POLL_SECONDS = 1.0

OPEN = [state.value for state in OPEN_STATES]


class DispatchRefused(Conflict):
    """The action cannot be sent (409); ``code`` is a protocol error code
    when the agent would have refused it the same way."""

    def __init__(self, message: str, code: str = "unsupported") -> None:
        super().__init__(message)
        self.code = code


def machine_principal(conn_or_machine: Connection | Machine) -> Principal:
    """The agent's own results are recorded as its machine (PLAN-004 §2.4)."""
    if isinstance(conn_or_machine, Connection):
        machine_id, name = conn_or_machine.machine_id, conn_or_machine.machine_name
    else:
        machine_id, name = conn_or_machine.machine_id, conn_or_machine.name
    return Principal(kind="machine", id=machine_id, machine_id=machine_id, machine_name=name)


def ttl_for(kind: AgentActionKind, settings: Settings) -> timedelta:
    if kind is AgentActionKind.LIST_SESSIONS:
        return timedelta(seconds=settings.agent_list_ttl_seconds)
    return timedelta(seconds=settings.agent_action_ttl_seconds)


async def _announce(db: AsyncSession, row: AgentAction) -> None:
    await notify(
        db,
        "agent",
        {
            "machine_id": row.machine_id,
            "change": "action",
            "action_id": row.action_id,
            "kind": row.kind,
            "state": row.state,
        },
    )


async def dispatch(
    db: AsyncSession,
    machine_id: str,
    kind: AgentActionKind,
    params: dict[str, Any],
    *,
    actor: Principal,
    settings: Settings,
    proposal_id: str | None = None,
    ttl: timedelta | None = None,
) -> AgentAction:
    """Queue one action for one machine (the caller commits; the agent
    hears of it only then). Raises NotFound, Invalid, or DispatchRefused
    (409): agents off, machine revoked or not enabled, no agent connected,
    or a capability this agent does not have."""
    if not settings.agent_enabled:
        raise DispatchRefused("machine agents are off on this Beacon (BEACON_AGENT_ENABLED)")
    # Locked: a disable or revoke of this machine waits until this action
    # is committed, and then finds it among the actions it expires.
    machine = await db.get(Machine, machine_id, with_for_update=True)
    if machine is None:
        raise NotFound(f"no machine {machine_id!r}")
    if machine.revoked_at is not None:
        raise DispatchRefused(f"{machine.name} is revoked")
    if not machine.agent_enabled:
        raise DispatchRefused(f"the agent is not enabled for {machine.name}")
    now = utcnow()
    conn = await presence.online_connection(db, machine_id, now)
    if conn is None:
        raise DispatchRefused(f"no agent connected for {machine.name}")
    try:
        clean = proto.validate_params(kind, params)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"]) or kind.value
        raise Invalid(f"invalid {kind.value} params: {where}: {first['msg']}") from None
    # Only a person may hand a session an unlimited tool (a bare Bash):
    # whatever acts for one (the chat, a policy) is held to narrow rules.
    if actor.kind != "human":
        wide = [rule for rule in clean.get("allowed_tools", []) if proto.is_catch_all(rule)]
        if wide:
            raise Invalid(f"only a person may allow these tool rules: {', '.join(wide)}")
    caps = conn.capabilities or {}
    if kind is AgentActionKind.START_SESSION:
        mode = clean["mode"]
        if not caps.get(mode):
            raise DispatchRefused(f"{machine.name}'s agent cannot start {mode} sessions")

    row = AgentAction(
        action_id=str(uuid.uuid4()),
        machine_id=machine_id,
        kind=kind.value,
        params=clean,
        params_digest=audit.digest(clean) or "",
        session_id=clean.get("session_id"),
        proposal_id=proposal_id,
        actor_kind=actor.kind,
        actor_id=actor.id,
        state=AgentActionState.QUEUED.value,
        created_at=now,
        expires_at=now + (ttl or ttl_for(kind, settings)),
    )
    db.add(row)
    await db.flush()
    audit.record(
        db,
        actor,
        "agent.dispatch",
        target=row.action_id,
        payload={"machine_id": machine_id, "kind": kind.value, "params": clean},
    )
    await wake_for_action(db, row.action_id)
    await _announce(db, row)
    return row


async def wait_result(
    sessions: async_sessionmaker[AsyncSession], action_id: str, seconds: float
) -> AgentAction:
    """The action's row once it is terminal, or as it is after ``seconds``."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while True:
        async with sessions() as db:
            row = await db.get_one(AgentAction, action_id)
        remaining = deadline - loop.time()
        if AgentActionState(row.state) in TERMINAL_STATES or remaining <= 0:
            return row
        await asyncio.sleep(min(POLL_SECONDS, remaining))


# --- server -> agent -----------------------------------------------------------------


def action_frame(row: AgentAction) -> str:
    return proto.encode(
        "action",
        {
            "action_id": row.action_id,
            "kind": row.kind,
            "expires_at": row.expires_at.isoformat(),
            "params": row.params,
        },
    )


async def _claim(db: AsyncSession, conn: Connection, row: AgentAction, now: datetime) -> str | None:
    """The frame to send for one open action of ``conn``'s machine, with
    the row marked ``sent`` (the caller commits); None when it must not go
    out. An accepted action is sent again even past its expiry: the agent
    answers a repeat from its own record and never runs it twice."""
    if row.machine_id != conn.machine_id:  # never another machine's action
        log.error("refusing to send action %s to the wrong machine", row.action_id)
        return None
    if row.state != AgentActionState.ACCEPTED.value and row.expires_at <= now:
        await _expire(db, row, now)
        return None
    machine = await db.get(Machine, row.machine_id)
    if machine is None or machine.revoked_at is not None or not machine.agent_enabled:
        await _expire(db, row, now, "the machine's agent was disabled or revoked")
        return None
    if row.state == AgentActionState.QUEUED.value:
        row.state = AgentActionState.SENT.value
        row.sent_at = now
        await _announce(db, row)
    return action_frame(row)


async def deliver(
    sessions: async_sessionmaker[AsyncSession], registry: Registry, action_id: str
) -> None:
    """Send one action, if its machine's socket is in this process."""
    async with sessions() as db:
        row = await db.get(AgentAction, action_id, with_for_update=True)
        if row is None or row.state not in OPEN:
            return
        conn = registry.get(row.machine_id)
        if conn is None:
            return  # another process holds it, or the machine went away
        frame = await _claim(db, conn, row, utcnow())
        await db.commit()
    if frame is not None:
        await conn.send(frame)


async def deliver_to(sessions: async_sessionmaker[AsyncSession], conn: Connection) -> None:
    """Every open action of ``conn``'s machine, oldest first (after a connect)."""
    frames: list[str] = []
    async with sessions() as db:
        rows = await db.scalars(
            select(AgentAction)
            .where(AgentAction.machine_id == conn.machine_id, AgentAction.state.in_(OPEN))
            .order_by(AgentAction.created_at, AgentAction.action_id)
            .with_for_update(skip_locked=True)
        )
        now = utcnow()
        for row in list(rows):
            frame = await _claim(db, conn, row, now)
            if frame is not None:
                frames.append(frame)
        await db.commit()
    for frame in frames:
        await conn.send(frame)


# --- agent -> server -----------------------------------------------------------------


async def _own_row(db: AsyncSession, conn: Connection, action_id: str) -> AgentAction | None:
    row = await db.get(AgentAction, action_id, with_for_update=True)
    if row is None or row.machine_id != conn.machine_id:
        # Unknown, or another machine's: an agent can only answer its own.
        log.warning("agent of %s answered an action that is not its own", conn.machine_name)
        return None
    return row


async def apply_ack(
    sessions: async_sessionmaker[AsyncSession], conn: Connection, ack: proto.ActionAck
) -> None:
    async with sessions() as db:
        row = await _own_row(db, conn, ack.action_id)
        if row is None or not ack.accepted:
            return  # a refusal is followed by its result, which says why
        if row.state in (AgentActionState.QUEUED.value, AgentActionState.SENT.value):
            row.state = AgentActionState.ACCEPTED.value
            await _announce(db, row)
            await db.commit()


async def apply_result(
    sessions: async_sessionmaker[AsyncSession], conn: Connection, message: proto.ActionResult
) -> None:
    async with sessions() as db:
        row = await _own_row(db, conn, message.action_id)
        if row is None:
            return
        if row.state == AgentActionState.EXPIRED.value:
            # Expired is final: the late answer is kept in the audit log only.
            audit.record(
                db,
                machine_principal(conn),
                "agent.late_result",
                target=row.action_id,
                payload={"ok": message.ok, "error": message.error and message.error.code},
                outcome="ok" if message.ok else "error",
            )
            await db.commit()
            return
        if row.state not in OPEN:
            return  # already final (a redelivered action answered again)
        was_accepted = row.state == AgentActionState.ACCEPTED.value
        row.finished_at = utcnow()
        if message.ok:
            row.state = AgentActionState.SUCCEEDED.value
            row.result = message.result
            started = (message.result or {}).get("session_id")
            if row.kind == AgentActionKind.START_SESSION.value and isinstance(started, str):
                try:
                    row.session_id = str(uuid.UUID(started))
                except ValueError:
                    log.warning("start_session result with a bad session id")
        else:
            assert message.error is not None
            # Refused before running (never accepted): rejected; else failed.
            row.state = (
                AgentActionState.FAILED.value if was_accepted else AgentActionState.REJECTED.value
            )
            row.error_code = message.error.code
            row.error_message = message.error.message
        audit.record(
            db,
            machine_principal(conn),
            "agent.result",
            target=row.action_id,
            payload={"state": row.state, "result": row.result, "error": row.error_code},
            outcome="ok" if message.ok else "error",
        )
        await _announce(db, row)
        await executor.finish_agent_action(db, row, machine_principal(conn))
        await db.commit()


async def apply_exit(
    sessions: async_sessionmaker[AsyncSession], conn: Connection, message: proto.SessionExited
) -> None:
    """A managed session ended: its outcome goes into the result of the
    action that started (or last resumed) it, on this machine only."""
    async with sessions() as db:
        row = await db.scalar(
            select(AgentAction)
            .where(
                AgentAction.machine_id == conn.machine_id,
                AgentAction.session_id == message.session_id,
                AgentAction.kind.in_(
                    [AgentActionKind.START_SESSION.value, AgentActionKind.SEND_INPUT.value]
                ),
                AgentAction.state == AgentActionState.SUCCEEDED.value,
            )
            .order_by(AgentAction.created_at.desc())
            .limit(1)
            .with_for_update()
        )
        if row is None:
            log.info("session %s exited; no action of this machine started it", message.session_id)
            return
        if "exit" in (row.result or {}):
            return  # this run's exit is recorded already (the agent re-sent it)
        exit_info = message.model_dump(exclude={"session_id"}, exclude_none=True)
        row.result = {**(row.result or {}), "exit": exit_info}
        audit.record(
            db,
            machine_principal(conn),
            "agent.session_exited",
            target=row.action_id,
            payload={"session_id": message.session_id, "exit_code": message.exit_code},
        )
        await _announce(db, row)
        await db.commit()


# --- expiry ------------------------------------------------------------------------


async def _expire(
    db: AsyncSession, row: AgentAction, now: datetime, reason: str | None = None
) -> None:
    row.state = AgentActionState.EXPIRED.value
    row.finished_at = now
    row.error_code = "expired"
    if reason is None:
        delivered = row.sent_at is not None
        reason = "no result from the agent" if delivered else "never delivered in time"
    row.error_message = reason
    audit.record(
        db,
        SYSTEM,
        "agent.expired",
        target=row.action_id,
        payload={"machine_id": row.machine_id, "kind": row.kind},
        outcome="error",
    )
    await _announce(db, row)
    await executor.finish_agent_action(db, row, SYSTEM)


async def expire_due(db: AsyncSession, now: datetime) -> int:
    """Expire undelivered actions past ``expires_at``, and accepted ones
    whose result never came. The caller commits."""
    rows = await db.scalars(
        select(AgentAction)
        .where(
            (
                AgentAction.state.in_([AgentActionState.QUEUED.value, AgentActionState.SENT.value])
                & (AgentAction.expires_at <= now)
            )
            | (
                (AgentAction.state == AgentActionState.ACCEPTED.value)
                & (AgentAction.expires_at <= now - ACCEPTED_GRACE)
            )
        )
        .with_for_update(skip_locked=True)
    )
    count = 0
    for row in list(rows):
        await _expire(db, row, now)
        count += 1
    return count


async def refuse_open_for_machine(db: AsyncSession, machine_id: str, now: datetime) -> None:
    """Revoked or disabled: nothing still queued for it may ever be sent.
    Each action ends ``expired``, audited like any other (the caller commits)."""
    rows = await db.scalars(
        select(AgentAction)
        .where(
            AgentAction.machine_id == machine_id,
            AgentAction.state.in_([AgentActionState.QUEUED.value, AgentActionState.SENT.value]),
        )
        .with_for_update()
    )
    for row in list(rows):
        await _expire(db, row, now, "the machine's agent was disabled or revoked")
