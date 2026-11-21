"""In-process fan-out of live updates to connected panels.

Each open panel (one SSE connection) gets its own bounded queue. Publishing
never waits: a slow or stuck browser loses its *oldest* messages, never slows
down event ingestion. Losing an old message is harmless because each one is a
full, current snapshot of a session, and the panel reloads the whole list
whenever its stream reconnects.

One process only. Running several uvicorn workers would need a shared channel
(Postgres LISTEN/NOTIFY), which Beacon does not need yet.
"""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

Message = dict[str, Any]


class Hub:
    def __init__(self, queue_size: int = 256) -> None:
        self._queue_size = queue_size
        self._subscribers: set[asyncio.Queue[Message]] = set()

    def __len__(self) -> int:
        return len(self._subscribers)

    # @contextmanager turns a generator into a `with` block: the code before
    # `yield` runs on entry, the `finally` on exit, even if the client
    # disconnects with an exception. That guarantees the queue is removed.
    @contextmanager
    def subscribe(self) -> Iterator[asyncio.Queue[Message]]:
        queue: asyncio.Queue[Message] = asyncio.Queue(maxsize=self._queue_size)
        self._subscribers.add(queue)
        try:
            yield queue
        finally:
            self._subscribers.discard(queue)

    def publish(self, message: Message) -> None:
        for queue in self._subscribers:
            if queue.full():
                queue.get_nowait()  # drop the oldest
            queue.put_nowait(message)
