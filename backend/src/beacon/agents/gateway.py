"""``/api/agent/ws``: where machine agents connect (PLAN-009, ADR-035).

The agent connects **out** to Beacon; Beacon never opens a connection to a
machine and holds no shell credential for any host. The principal is
``agent_conn`` (PLAN-004 §2.3): the machine's ``bm_…`` token on the upgrade
**and** the machine's opt-in flag **and** the server's master switch. The
server stamps every action and result with the machine the socket belongs
to; nothing the agent sends names a machine, so a socket can only ever see
and answer its own machine's actions.

Refusals happen before ``accept()`` with a real HTTP answer (401 unknown or
revoked token, 403 not enabled), as v1's ``/device/ws`` did. After accept,
close codes say why: 4400 protocol error, 4401 revoked, 4403 disabled, 4409
superseded by a newer connection of the same machine, 4426 no common
protocol version, 4429 too many messages; 1001 when Beacon shuts down or the
agent stops reading what it is sent.

No database transaction is open while a frame is written to a socket: a
slow or stuck agent can hold up only itself.
"""

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Awaitable
from datetime import datetime
from typing import Any

from fastapi import APIRouter, WebSocket
from fastapi.responses import PlainTextResponse
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.websockets import WebSocketDisconnect

from beacon import audit, machines
from beacon.agents import dispatch
from beacon.agents import protocol as proto
from beacon.agents.presence import HEARTBEAT_RESOLUTION
from beacon.agents.registry import Connection, Registry
from beacon.auth.principals import bearer_token
from beacon.clock import utcnow
from beacon.config import Settings
from beacon.models import AgentConnection, Machine
from beacon.realtime.bus import notify

log = logging.getLogger(__name__)

router = APIRouter()

# How long a new socket has to say hello before it is closed.
HELLO_TIMEOUT_SECONDS = 10.0
# Far more than an agent needs (a heartbeat every 30 s, an ack and a result
# per action, an exit per session); more than this is a broken or hostile
# agent, and its socket is closed (4429) rather than let it load the database.
MAX_MESSAGES_PER_MINUTE = 600


class AgentGateway:
    """The app process's agent sockets and what they say. One per app
    (``app.state.agents``)."""

    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], settings: Settings
    ) -> None:
        self.sessions = session_factory
        self.settings = settings
        self.registry = Registry()
        # Strong references to background tasks (asyncio only keeps weak
        # ones; an unreferenced task can be garbage-collected mid-run).
        self._tasks: set[asyncio.Task[Any]] = set()

    def spawn(self, coro: Awaitable[Any]) -> None:
        task: asyncio.Task[Any] = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._done)

    def _done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error("agent gateway task failed", exc_info=task.exception())

    async def shutdown(self) -> None:
        await self.registry.close_all()
        for task in list(self._tasks):
            task.cancel()
        for task in list(self._tasks):
            with contextlib.suppress(BaseException):
                await task

    # --- connecting ---------------------------------------------------------------

    async def _authorize(self, websocket: WebSocket) -> Machine | None:
        """The machine, or None after sending the denial."""
        token = bearer_token(websocket.headers.get("authorization"))
        async with self.sessions() as db:
            machine = await machines.authenticate(db, token) if token else None
        if machine is None:
            await _deny(websocket, 401, "unknown or revoked machine token")
            return None
        if not self.settings.agent_enabled:
            await _deny(
                websocket, 403, "machine agents are off on this Beacon (BEACON_AGENT_ENABLED)"
            )
            return None
        if not machine.agent_enabled:
            await _deny(
                websocket,
                403,
                f"the agent is not enabled for {machine.name}; ask Beacon's operator to enable it",
            )
            return None
        return machine

    async def handle(self, websocket: WebSocket) -> None:
        """One agent connection, from upgrade to close."""
        machine = await self._authorize(websocket)
        if machine is None:
            return
        await websocket.accept()
        try:
            async with asyncio.timeout(HELLO_TIMEOUT_SECONDS):
                text = await _receive_text(websocket)
            envelope, hello = proto.decode(text, proto.AGENT_MESSAGES)
            if not isinstance(hello, proto.Hello):
                raise proto.ProtocolError(f"expected hello, got {envelope.type!r}")
        except (TimeoutError, proto.ProtocolError, WebSocketDisconnect) as exc:
            log.info("agent of %s: no valid hello (%s)", machine.name, exc)
            with contextlib.suppress(Exception):
                await websocket.close(proto.CLOSE_PROTOCOL_ERROR, "expected a valid hello")
            return
        common = proto.PROTOCOLS & set(hello.protocols)
        if not common:
            await websocket.close(proto.CLOSE_NO_COMMON_VERSION, "no common protocol version")
            return

        conn = Connection(
            machine_id=machine.machine_id,
            machine_name=machine.name,
            conn_id=str(uuid.uuid4()),
            websocket=websocket,
            platform=hello.platform,
            capabilities=hello.capabilities.model_dump(exclude_none=True)
            | {"orphan_on_restart": hello.orphan_on_restart},
        )
        old = self.registry.add(conn)
        try:
            if old is not None:
                log.info("agent of %s reconnected; closing its older socket", machine.name)
                await old.close(proto.CLOSE_SUPERSEDED, "superseded by a newer connection")
            await self._record_connect(conn, hello, max(common), superseded=old)
            # A revoke or disable that committed while this socket was being
            # set up sent its close notice before the socket was registered.
            if not await self._still_allowed(conn):
                return
            log.info(
                "agent of %s connected (version %r, %s)",
                machine.name,
                hello.agent_version,
                hello.platform,
            )
            await conn.send(
                proto.encode(
                    "welcome",
                    proto.Welcome(
                        protocol=max(common),
                        machine=machine.name,
                        heartbeat_s=proto.HEARTBEAT_SECONDS,
                    ),
                )
            )
            await self.deliver_to(conn)
            await self._serve(conn)
        except WebSocketDisconnect as exc:
            if conn.close_code is None:
                conn.close_code = exc.code
        except proto.ProtocolError as exc:
            log.warning("agent of %s broke the protocol: %s", machine.name, exc)
            await conn.close(proto.CLOSE_PROTOCOL_ERROR, str(exc))
        finally:
            if self.registry.remove(conn):
                await self._record_disconnect(conn)
            log.info("agent of %s disconnected (%s)", machine.name, conn.close_code)

    async def _serve(self, conn: Connection) -> None:
        loop = asyncio.get_running_loop()
        window_start, count = loop.time(), 0
        last_beat = utcnow()
        while True:
            text = await _receive_text(conn.websocket)
            if loop.time() - window_start >= 60:
                window_start, count = loop.time(), 0
            count += 1
            if count > MAX_MESSAGES_PER_MINUTE:
                log.warning("agent of %s sends too many messages; closing it", conn.machine_name)
                await conn.close(proto.CLOSE_TOO_MANY_MESSAGES, "too many messages")
                return
            envelope, message = proto.decode(text, proto.AGENT_MESSAGES)
            if isinstance(message, proto.Heartbeat):
                now = utcnow()
                if now - last_beat >= HEARTBEAT_RESOLUTION:
                    last_beat = now
                    if not await self._heartbeat(conn, message, now):
                        return
            elif isinstance(message, proto.Hello):
                raise proto.ProtocolError("hello sent twice")
            else:
                await self.handle_message(conn, message)

    def _refusal(self, machine: Machine | None) -> tuple[int, str] | None:
        """Why this machine's agent may no longer be connected, if it may not."""
        if machine is None or machine.revoked_at is not None:
            return proto.CLOSE_REVOKED, "machine revoked"
        if not machine.agent_enabled or not self.settings.agent_enabled:
            return proto.CLOSE_DISABLED, "agent disabled"
        return None

    async def _still_allowed(self, conn: Connection) -> bool:
        """False (and the socket closed) when the machine was revoked or
        disabled. The transaction ends before the socket is touched."""
        async with self.sessions() as db:
            refusal = self._refusal(await db.get(Machine, conn.machine_id))
        if refusal is not None:
            await conn.close(*refusal)
            return False
        return True

    async def _heartbeat(self, conn: Connection, beat: proto.Heartbeat, now: datetime) -> bool:
        """Record a heartbeat; False (and the socket closed) when the machine
        was revoked or disabled meanwhile and the close notice was missed."""
        async with self.sessions() as db:
            refusal = self._refusal(await db.get(Machine, conn.machine_id))
            if refusal is None:
                await db.execute(
                    update(AgentConnection)
                    .where(
                        AgentConnection.machine_id == conn.machine_id,
                        AgentConnection.conn_id == conn.conn_id,
                    )
                    .values(last_heartbeat_at=now, managed_sessions=beat.managed_running)
                )
                await db.commit()
        if refusal is not None:
            await conn.close(*refusal)
            return False
        return True

    async def _record_connect(
        self,
        conn: Connection,
        hello: proto.Hello,
        version: int,
        *,
        superseded: Connection | None = None,
    ) -> None:
        """Presence, and an audit row for the connect (and for the older
        connection it replaced), in one transaction."""
        now = utcnow()
        values: dict[str, Any] = {
            "conn_id": conn.conn_id,
            "connected_at": now,
            "disconnected_at": None,
            "close_code": None,
            "last_heartbeat_at": now,
            "agent_version": hello.agent_version,
            "protocol_version": version,
            "platform": hello.platform,
            "capabilities": conn.capabilities,
            "managed_sessions": sum(1 for m in hello.managed if m.state == "running"),
        }
        async with self.sessions() as db:
            await db.execute(
                insert(AgentConnection)
                .values(machine_id=conn.machine_id, **values)
                .on_conflict_do_update(
                    index_elements=["machine_id"],
                    set_=values,
                    # Two connects of one machine committing out of order:
                    # the newer connection keeps the row.
                    where=AgentConnection.connected_at <= now,
                )
            )
            actor = dispatch.machine_principal(conn)
            audit.record(
                db,
                actor,
                "agent.connect",
                target=conn.machine_id,
                payload={
                    "conn_id": conn.conn_id,
                    "agent_version": hello.agent_version,
                    "platform": hello.platform,
                },
            )
            if superseded is not None:
                audit.record(
                    db,
                    actor,
                    "agent.superseded",
                    target=conn.machine_id,
                    payload={"conn_id": superseded.conn_id, "by": conn.conn_id},
                )
            await notify(db, "agent", {"machine_id": conn.machine_id, "change": "connected"})
            await db.commit()

    async def _record_disconnect(self, conn: Connection) -> None:
        try:
            async with self.sessions() as db:
                # Only this connection's row: a newer one may already own it.
                await db.execute(
                    update(AgentConnection)
                    .where(
                        AgentConnection.machine_id == conn.machine_id,
                        AgentConnection.conn_id == conn.conn_id,
                    )
                    .values(disconnected_at=utcnow(), close_code=conn.close_code)
                )
                await notify(db, "agent", {"machine_id": conn.machine_id, "change": "disconnected"})
                await db.commit()
        except Exception:
            log.exception("cannot record the disconnect of %s", conn.machine_name)

    async def close_machine(self, machine_id: str, code: int, reason: str = "") -> None:
        await self.registry.close(machine_id, code, reason)

    async def deliver(self, action_id: str) -> None:
        """Send one queued action, if its machine's socket is here."""
        await dispatch.deliver(self.sessions, self.registry, action_id)

    async def deliver_pending(self) -> None:
        """Send every open action whose machine's socket is here."""
        for machine_id in self.registry.machine_ids():
            conn = self.registry.get(machine_id)
            if conn is not None:
                await dispatch.deliver_to(self.sessions, conn)

    async def deliver_to(self, conn: Connection) -> None:
        """Send a (re)connected machine its open actions."""
        await dispatch.deliver_to(self.sessions, conn)

    async def handle_message(self, conn: Connection, message: proto.Model) -> None:
        """An ack, a result or a session exit from ``conn``'s agent. The
        machine is the socket's, never anything the message says."""
        if isinstance(message, proto.ActionAck):
            await dispatch.apply_ack(self.sessions, conn, message)
        elif isinstance(message, proto.ActionResult):
            await dispatch.apply_result(self.sessions, conn, message)
        elif isinstance(message, proto.SessionExited):
            await dispatch.apply_exit(self.sessions, conn, message)


async def _receive_text(websocket: WebSocket) -> str:
    """The next text frame. Binary frames are a protocol error; a close
    frame raises WebSocketDisconnect."""
    message = await websocket.receive()
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(message.get("code", 1000), message.get("reason"))
    text = message.get("text")
    if text is None:
        raise proto.ProtocolError("binary frames are not part of the protocol")
    return str(text)


async def _deny(websocket: WebSocket, status_code: int, detail: str) -> None:
    """Refuse the upgrade with a real HTTP status. Not every ASGI server
    supports the denial extension; without it, accept and close at once
    with the matching 44xx code."""
    try:
        await websocket.send_denial_response(PlainTextResponse(detail, status_code=status_code))
    except RuntimeError:
        await websocket.accept()
        code = proto.CLOSE_REVOKED if status_code == 401 else proto.CLOSE_DISABLED
        await websocket.close(code=code, reason=detail[:120])


@router.websocket("/agent/ws")
async def agent_ws(websocket: WebSocket) -> None:
    gateway: AgentGateway = websocket.app.state.agents
    await gateway.handle(websocket)


async def mark_all_disconnected(db: AsyncSession) -> None:
    """At app start: no socket survives a restart, so any open row is stale."""
    await db.execute(
        update(AgentConnection)
        .where(AgentConnection.disconnected_at.is_(None))
        .values(disconnected_at=utcnow())
    )
