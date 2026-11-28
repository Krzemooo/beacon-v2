"""Running chat turns inside the app process.

A turn runs in its own asyncio task, not in the HTTP response: the response
only reads the turn's events from a queue. So a closed browser tab does not
kill the turn mid-write; it sets ``cancel``, and the turn stops at the next
safe point and marks its answer ``interrupted``.

One turn per conversation at a time, across processes: a Postgres
*advisory lock* (``pg_try_advisory_lock``), held on a connection of its own
for the whole turn. If the process dies, the connection closes and Postgres
releases the lock by itself.
"""

import asyncio
import logging
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, async_sessionmaker

from beacon.ai.client import AiClient
from beacon.ai.loop import TurnEvent, TurnState, run_turn
from beacon.config import Settings
from beacon.errors import Conflict

log = logging.getLogger(__name__)

# The advisory-lock namespace for chat turns (the two-key form), so these
# locks never collide with any other use of advisory locks.
LOCK_CLASS = 8008
_TRY_LOCK = text("SELECT pg_try_advisory_lock(:cls, hashtext(:key))")
_UNLOCK = text("SELECT pg_advisory_unlock(:cls, hashtext(:key))")
# How long a continuation (after an Approve click) waits for a running turn.
CONTINUE_WAIT_SECONDS = 120.0


@dataclass
class TurnHandle:
    """What the HTTP response holds: the events, and the off switch."""

    queue: asyncio.Queue[TurnEvent | None] = field(default_factory=asyncio.Queue)
    cancel: asyncio.Event = field(default_factory=asyncio.Event)


class ChatRunner:
    def __init__(
        self,
        engine: AsyncEngine,
        session_factory: async_sessionmaker[AsyncSession],
        ai: AiClient,
        settings: Settings,
    ) -> None:
        self.engine = engine
        self.session_factory = session_factory
        self.ai = ai
        self.settings = settings
        # Running turns. asyncio keeps only weak references to tasks, so a
        # task nobody holds can be garbage-collected mid-run.
        self.tasks: set[asyncio.Task[None]] = set()

    async def _lock(self, conversation_id: str) -> AsyncConnection | None:
        conn = await self.engine.connect()
        try:
            got = await conn.scalar(_TRY_LOCK, {"cls": LOCK_CLASS, "key": conversation_id})
            # The lock is per connection, not per transaction: end the
            # transaction so the connection does not sit "idle in transaction".
            await conn.commit()
        except BaseException:
            await conn.close()
            raise
        if not got:
            await conn.close()
            return None
        return conn

    async def start(self, conversation_id: str, model: str, user_text: str | None) -> TurnHandle:
        """Start a turn now, or Conflict (409) if one is already running."""
        conn = await self._lock(conversation_id)
        if conn is None:
            raise Conflict("this conversation is already answering; wait for it to finish")
        handle = TurnHandle()
        self._spawn(conversation_id, model, user_text, handle, conn)
        return handle

    def continue_later(self, conversation_id: str, model: str) -> None:
        """Let the model react to a decided proposal: a turn with no new
        message and nobody listening, run when the conversation is free."""

        async def wait_and_run() -> None:
            deadline = asyncio.get_running_loop().time() + CONTINUE_WAIT_SECONDS
            while True:
                conn = await self._lock(conversation_id)
                if conn is not None:
                    break
                if asyncio.get_running_loop().time() > deadline:
                    log.warning("no continuation for %s: still busy", conversation_id)
                    return
                await asyncio.sleep(0.5)
            handle = TurnHandle()
            await self._run(conversation_id, model, None, handle, conn)

        self._track(asyncio.create_task(wait_and_run()))

    def _spawn(
        self,
        conversation_id: str,
        model: str,
        user_text: str | None,
        handle: TurnHandle,
        conn: AsyncConnection,
    ) -> None:
        self._track(asyncio.create_task(self._run(conversation_id, model, user_text, handle, conn)))

    def _track(self, task: asyncio.Task[None]) -> None:
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _run(
        self,
        conversation_id: str,
        model: str,
        user_text: str | None,
        handle: TurnHandle,
        conn: AsyncConnection,
    ) -> None:
        state = TurnState(
            conversation_id=conversation_id,
            model=model,
            settings=self.settings,
            session_factory=self.session_factory,
            ai=self.ai,
            cancel=handle.cancel,
        )
        try:
            async for event in run_turn(state, user_text):
                handle.queue.put_nowait(event)
        except Exception:
            log.exception("chat turn in %s failed", conversation_id)
            handle.queue.put_nowait(
                TurnEvent("error", {"kind": "ai_failed", "detail": "Beacon failed; see its log"})
            )
        finally:
            handle.queue.put_nowait(None)
            try:
                await conn.execute(_UNLOCK, {"cls": LOCK_CLASS, "key": conversation_id})
                await conn.commit()
            finally:
                await conn.close()

    async def shutdown(self) -> None:
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
