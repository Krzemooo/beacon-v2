"""The agent's connection to Beacon: connect out, say hello, keep the
heartbeat, take actions, reconnect.

The agent never listens on a port. It opens one WebSocket **to** Beacon
(``wss://<beacon>/api/agent/ws``) with the machine's token and keeps it
open; everything Beacon asks for arrives on it.

Reconnecting (PLAN-009, the same rules as v1's device protocol):

* after an ordinary drop: "full jitter" exponential backoff, a random
  delay between 0 and min(60 s, 1 s x 2^attempt), so a Beacon restart is
  not met by every agent in the same second;
* refused (HTTP 401/403, close 4401/4403): a fixed 5 minutes, and a log
  line that names the fix;
* superseded (4409): another agent for this machine took over: wait 1-2
  minutes, doubling up to 30, and try again.

``beacon-agent reconnect`` cuts any wait short (it touches a file in the
agent directory; nothing listens on a socket).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
import ssl
import sys
from dataclasses import dataclass
from datetime import timedelta
from enum import Enum
from pathlib import Path
from typing import Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from beacon_agent import __version__, protocol
from beacon_agent.actionlog import ActionLog, write_private
from beacon_agent.actions.base import Executor
from beacon_agent.config import Config
from beacon_agent.protocol import ProtocolError, iso, utcnow

log = logging.getLogger(__name__)

BACKOFF_BASE = 1.0
BACKOFF_MAX = 60.0
AUTH_BACKOFF = 300.0
# Another agent took this machine's connection over (4409): wait long and
# grow the wait, so two agents on one machine cannot take turns in a tight
# loop, but keep trying, so the survivor of a restart is not left down.
SUPERSEDED_BACKOFF = 120.0
SUPERSEDED_BACKOFF_MAX = 1800.0
WELCOME_TIMEOUT = 10.0
# How far ahead of Beacon's clock this machine's may be before an action
# that Beacon still considers valid would be refused as expired.
CLOCK_SKEW = timedelta(seconds=30)
RECONNECT_POLL = 1.0

CLOSE_REVOKED = 4401
CLOSE_DISABLED = 4403
CLOSE_SUPERSEDED = 4409
CLOSE_NO_COMMON_VERSION = 4426


class Outcome(Enum):
    DROPPED = "dropped"  # try again soon
    REFUSED = "refused"  # credentials or opt-in: wait 5 minutes
    SUPERSEDED = "superseded"  # another agent took over: wait long, then retry
    STOPPED = "stopped"  # asked to stop


def platform_name() -> str:
    if sys.platform.startswith("linux"):
        return "linux"
    if sys.platform == "win32":
        return "win32"
    return "darwin"


def tls_context(config: Config) -> ssl.SSLContext | None:
    if not config.beacon_url.startswith("https://"):
        return None
    context = ssl.create_default_context(cafile=str(config.ca_file) if config.ca_file else None)
    if config.tls_allow_legacy_ca:
        # Python 3.13+ refuses CAs without keyUsage (VERIFY_X509_STRICT);
        # browsers and curl accept them. Opt-in only, like the reporter.
        context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return context


def superseded_delay(times: int) -> float:
    """The wait after the ``times``-th takeover in a row (0 for the first):
    doubling from SUPERSEDED_BACKOFF to SUPERSEDED_BACKOFF_MAX, with jitter."""
    ceiling = min(SUPERSEDED_BACKOFF_MAX, SUPERSEDED_BACKOFF * 2**times)
    return random.uniform(ceiling / 2, ceiling)


def full_jitter(attempt: int) -> float:
    return random.uniform(0, min(BACKOFF_MAX, BACKOFF_BASE * 2**attempt))


@dataclass
class Status:
    """What ``beacon-agent status`` shows; written to status.json."""

    state: str = "starting"
    since: str = ""
    detail: str = ""
    next_attempt_in: float | None = None


class Agent:
    def __init__(
        self,
        config: Config,
        executor: Executor,
        actionlog: ActionLog,
        *,
        token: str,
        heartbeat_override: float | None = None,
    ) -> None:
        self.config = config
        self.executor = executor
        self.actionlog = actionlog
        self.token = token
        self.heartbeat_override = heartbeat_override
        self.ws: ClientConnection | None = None
        self.status = Status()
        self._stop = asyncio.Event()
        self._tasks: set[asyncio.Task[Any]] = set()
        # Actions running right now, by id: a re-sent id is not run twice.
        self._inflight: set[str] = set()
        # Messages from the executor (session_exited) waiting for a socket.
        self._outbox: list[tuple[str, dict[str, Any]]] = []
        executor.emit = self.emit

    @property
    def reconnect_file(self) -> Path:
        return self.config.home / "reconnect"

    def stop(self) -> None:
        """Stop after the current connection (closing it now)."""
        self._stop.set()
        if self.ws is not None:
            task = asyncio.ensure_future(self.ws.close())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    # --- the outer loop -------------------------------------------------------------

    async def run_forever(self) -> Outcome:
        attempt = 0
        superseded = 0
        await self.executor.start()
        try:
            while not self._stop.is_set():
                outcome, welcomed = await self.run_once()
                if welcomed:
                    attempt = 0
                if outcome is Outcome.STOPPED:
                    return outcome
                if outcome is Outcome.SUPERSEDED:
                    delay = superseded_delay(superseded)
                    superseded += 1
                    log.warning(
                        "another beacon-agent took over this machine's connection; "
                        "trying again in %.0f s (stop one of them)",
                        delay,
                    )
                elif outcome is Outcome.REFUSED:
                    superseded = 0
                    delay = AUTH_BACKOFF
                else:
                    superseded = 0
                    delay = full_jitter(attempt)
                    attempt += 1
                self._set_status("waiting", self.status.detail, next_attempt_in=round(delay, 1))
                await self._wait(delay)
            return Outcome.STOPPED
        finally:
            await self.executor.close()

    async def _wait(self, delay: float) -> None:
        """Sleep ``delay`` s, or less if asked to stop or to reconnect now."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + delay
        while not self._stop.is_set():
            remaining = deadline - loop.time()
            if remaining <= 0:
                return
            if self.reconnect_file.exists():
                with contextlib.suppress(OSError):
                    self.reconnect_file.unlink()
                log.info("reconnecting now (beacon-agent reconnect)")
                return
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), min(RECONNECT_POLL, remaining))

    async def run_once(self) -> tuple[Outcome, bool]:
        """One connection, from connect to close: (outcome, got a welcome)."""
        welcomed = False
        try:
            async with connect(
                self.config.ws_url,
                additional_headers={"Authorization": f"Bearer {self.token}"},
                user_agent_header=f"beacon-agent/{__version__}",
                ssl=tls_context(self.config),
                max_size=protocol.MAX_FRAME_BYTES,
                ping_interval=20,
                ping_timeout=20,
                open_timeout=15,
            ) as ws:
                self.ws = ws
                if self._stop.is_set():
                    # stop() ran while this connection was still opening, so it
                    # closed the previous socket. Nobody will close this one:
                    # the reader below only looks at the flag after a frame.
                    return Outcome.STOPPED, welcomed
                heartbeat_s = await self._handshake(ws)
                welcomed = True
                self._set_status("connected", f"to {self.config.beacon_url}")
                await self._flush_outbox()
                await self._serve(ws, heartbeat_s)
                if self._stop.is_set():
                    return Outcome.STOPPED, welcomed
                # The server closed the socket cleanly (a restart: 1001).
                return self._closed(ws.close_code, ws.close_reason or ""), welcomed
        except InvalidStatus as exc:
            status = exc.response.status_code
            body = exc.response.body.decode("utf-8", "replace")[:200] if exc.response.body else ""
            if status in (401, 403):
                self._refused(status, body)
                return Outcome.REFUSED, welcomed
            self._set_status("dropped", f"Beacon answered HTTP {status}")
            return Outcome.DROPPED, welcomed
        except ConnectionClosed as exc:
            code = exc.rcvd.code if exc.rcvd is not None else None
            reason = exc.rcvd.reason if exc.rcvd is not None else ""
            return self._closed(code, reason), welcomed
        except ProtocolError as exc:
            self._set_status("dropped", f"protocol error: {exc}")
            return Outcome.DROPPED, welcomed
        except (OSError, TimeoutError) as exc:
            self._set_status("dropped", f"cannot reach Beacon: {exc}")
            return Outcome.DROPPED, welcomed
        finally:
            self.ws = None

    def _refused(self, status: int | None, detail: str) -> None:
        if status in (401, CLOSE_REVOKED):
            fix = "the machine token is unknown or revoked; re-enroll this machine"
        else:
            fix = "the agent is not enabled for this machine (or on this Beacon); ask its operator"
        log.warning("Beacon refused the agent (%s %s): %s", status, detail, fix)
        self._set_status("refused", f"{status}: {fix}")

    def _closed(self, code: int | None, reason: str) -> Outcome:
        if code in (CLOSE_REVOKED, CLOSE_DISABLED):
            self._refused(code, reason)
            return Outcome.REFUSED
        if code == CLOSE_SUPERSEDED:
            self._set_status("superseded", "another agent for this machine took over")
            return Outcome.SUPERSEDED
        if code == CLOSE_NO_COMMON_VERSION:
            log.warning("Beacon speaks no protocol version this agent knows; update one of them")
            self._set_status("refused", "no common protocol version")
            return Outcome.REFUSED
        self._set_status("dropped", f"connection closed ({code} {reason})".strip())
        return Outcome.DROPPED

    # --- one connection ---------------------------------------------------------------

    async def _handshake(self, ws: ClientConnection) -> float:
        hello = {
            "agent_version": __version__,
            "protocols": list(protocol.PROTOCOLS),
            "platform": platform_name(),
            "capabilities": self.executor.capabilities(),
            "max_concurrent": self.config.max_concurrent,
            "managed": self.executor.managed(),
            "orphan_on_restart": self.executor.orphan_on_restart(),
        }
        await ws.send(protocol.encode("hello", hello))
        # asyncio.timeout: the block is cancelled if it runs longer, and
        # TimeoutError is raised in its place.
        async with asyncio.timeout(WELCOME_TIMEOUT):
            raw = await ws.recv()
        envelope = protocol.decode(raw)
        protocol.validate(envelope)
        if envelope.type != "welcome":
            raise ProtocolError(f"expected welcome, got {envelope.type}")
        log.info("connected to %s as %s", self.config.beacon_url, envelope.data["machine"])
        return float(self.heartbeat_override or envelope.data["heartbeat_s"])

    async def _serve(self, ws: ClientConnection, heartbeat_s: float) -> None:
        # The heartbeat runs beside the reader and dies with it: a dead
        # reader must not leave a heartbeat pretending the agent is alive.
        # (A failed heartbeat closes the socket, which ends the reader.)
        beat = asyncio.create_task(self._heartbeats(ws, heartbeat_s))
        try:
            await self._reader(ws)
        finally:
            beat.cancel()
            await asyncio.gather(beat, return_exceptions=True)

    async def _heartbeats(self, ws: ClientConnection, every: float) -> None:
        while True:
            await asyncio.sleep(every)
            try:
                await ws.send(
                    protocol.encode("heartbeat", {"managed_running": self.executor.running()})
                )
            except ConnectionClosed:
                return

    async def _reader(self, ws: ClientConnection) -> None:
        async for raw in ws:
            try:
                envelope = protocol.decode(raw)
            except ProtocolError as exc:
                log.warning("ignoring a malformed frame from Beacon: %s", exc)
                continue
            skew = abs((utcnow() - envelope.ts).total_seconds())
            if skew > CLOCK_SKEW.total_seconds():
                log.warning("this machine's clock is %.0f s off Beacon's", skew)
            if envelope.type == "action":
                await self._on_action(envelope.data)
            elif envelope.type == "welcome":
                log.warning("ignoring a second welcome")
            else:
                log.warning("ignoring a %s frame: agents do not take those", envelope.type)
            if self._stop.is_set():
                await ws.close()
                return

    async def emit(self, kind: str, data: dict[str, Any]) -> None:
        """Send a message now, or as soon as there is a connection."""
        ws = self.ws
        if ws is not None:
            try:
                await ws.send(protocol.encode(kind, data))
                return
            except ConnectionClosed:
                pass
        self._outbox.append((kind, data))

    async def _flush_outbox(self) -> None:
        pending, self._outbox = self._outbox, []
        for kind, data in pending:
            await self.emit(kind, data)

    # --- actions -------------------------------------------------------------------

    async def _send(self, kind: str, data: dict[str, Any]) -> None:
        if self.ws is not None:
            with contextlib.suppress(ConnectionClosed):
                await self.ws.send(protocol.encode(kind, data))

    async def _on_action(self, data: dict[str, Any]) -> None:
        action_id = protocol.action_id_of(data)
        if action_id is not None:
            stored = self.actionlog.stored(action_id)
            if stored is not None:
                # Seen before: answer with what happened then, never rerun.
                self.actionlog.append("repeat", action_id=action_id)
                await self._send("action_ack", {"action_id": action_id, "accepted": True})
                await self._send("action_result", stored)
                return
            if action_id in self._inflight:
                return  # running; its result will follow
            if self.actionlog.is_pending(action_id):
                result = protocol.result_error(
                    action_id, "internal", "the agent stopped while running this action"
                )
                self.actionlog.finish(action_id, result)
                await self._send("action_ack", {"action_id": action_id, "accepted": True})
                await self._send("action_result", result)
                return
        try:
            action = protocol.parse_action(data)
        except ProtocolError as exc:
            log.warning("refused an action: %s", exc)
            if action_id is None:
                self.actionlog.refuse(None, str(exc), None)
                return
            refusal = protocol.result_error(action_id, exc.code, str(exc))
            self.actionlog.refuse(action_id, str(exc), refusal)
            await self._send("action_ack", {"action_id": action_id, "accepted": False})
            await self._send("action_result", refusal)
            return
        if utcnow() > action.expires_at + CLOCK_SKEW:
            result = protocol.result_error(
                action.action_id, "expired", f"expired at {iso(action.expires_at)}"
            )
            self.actionlog.refuse(action.action_id, "expired", result)
            await self._send("action_ack", {"action_id": action.action_id, "accepted": False})
            await self._send("action_result", result)
            return

        self.actionlog.begin(action.action_id, action.kind, data.get("params", {}))
        self._inflight.add(action.action_id)
        await self._send("action_ack", {"action_id": action.action_id, "accepted": True})
        # Run it in its own task, so a slow action (a stop with a grace
        # period) does not hold up the next frame.
        task = asyncio.create_task(self._execute(action))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _execute(self, action: protocol.Action) -> None:
        try:
            result = protocol.sendable_result(await self.executor.run(action))
            self.actionlog.finish(action.action_id, result)
        finally:
            self._inflight.discard(action.action_id)
        await self.emit("action_result", result)

    # --- status file ----------------------------------------------------------------

    def _set_status(self, state: str, detail: str, *, next_attempt_in: float | None = None) -> None:
        if state != self.status.state:
            self.status.since = iso(utcnow())
        self.status.state = state
        self.status.detail = detail
        self.status.next_attempt_in = next_attempt_in
        try:
            write_private(
                self.config.home / "status.json",
                json.dumps(
                    {
                        "state": state,
                        "since": self.status.since,
                        "detail": detail,
                        "next_attempt_in": next_attempt_in,
                        "running_sessions": self.executor.running(),
                    }
                ),
            )
        except OSError:
            log.debug("cannot write status.json", exc_info=True)
