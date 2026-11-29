"""GET /api/stream: live updates for the panel, as Server-Sent Events.

SSE is a long-lived HTTP response the server keeps writing to, one
``event:``/``data:`` block per message. The browser's ``EventSource``
reconnects on its own after a drop, and sends the login cookie like any
other same-origin request. Simpler than a WebSocket when data only flows
from server to browser.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from beacon.api.deps import CurrentUser, HubDep
from beacon.clock import utcnow
from beacon.hub import Hub

router = APIRouter(tags=["stream"], dependencies=[CurrentUser])

# Under the 30-60 s idle timeout reverse proxies apply by default.
HEARTBEAT_SECONDS = 15.0


def sse_frame(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


async def event_stream(hub: Hub, heartbeat: float = HEARTBEAT_SECONDS) -> AsyncIterator[str]:
    """The response body: an async generator, so each ``yield`` is sent to
    the browser as soon as it is produced. It never ends on its own; it is
    cancelled when the client disconnects, and ``subscribe``'s ``finally``
    then removes the queue."""
    with hub.subscribe() as queue:
        # How long EventSource waits before reconnecting after a drop.
        yield "retry: 3000\n\n"
        yield sse_frame("hello", {"sent_at": utcnow().isoformat()})
        while True:
            try:
                message = await asyncio.wait_for(queue.get(), heartbeat)
            except TimeoutError:
                yield sse_frame("heartbeat", {"sent_at": utcnow().isoformat()})
                continue
            yield sse_frame(str(message.get("type", "message")), message)


@router.get("/stream")
async def stream(hub: HubDep) -> StreamingResponse:
    return StreamingResponse(
        event_stream(hub),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            # Proxies like nginx buffer responses by default, which would hold
            # every SSE message back until the stream ends, i.e. forever.
            "X-Accel-Buffering": "no",
        },
    )
