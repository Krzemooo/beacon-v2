"""Request body size limit.

FastAPI reads and parses the whole JSON body *before* a route's dependencies
(and so before authentication) run. Without a limit, anyone who can reach the
server could exhaust its memory with one huge unauthenticated POST.

This is a "pure ASGI" middleware: a class with ``__init__(app)`` and an async
``__call__(scope, receive, send)``. Unlike ``BaseHTTPMiddleware`` it does not
wrap the response in extra machinery, so streaming (SSE) responses pass
through untouched.
"""

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Largest legal IngestEvent: 40 transcript turns x 4000 chars = 160k chars,
# which JSON-escaped (worst case 6 bytes per char, "\u00XX") is ~960 kB, plus
# a few kB of other fields. 2 MiB leaves comfortable headroom while still
# bounding memory per request.
DEFAULT_MAX_BODY_BYTES = 2 * 1024 * 1024


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp, max_body_bytes: int = DEFAULT_MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response = JSONResponse({"detail": "request body too large"}, status_code=413)

        # Cheap path: the client announced a size that is already too big.
        # Reject before the app (or any buffering) gets involved.
        for name, value in scope["headers"]:
            if name == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    break  # malformed: fall through to counting the real bytes
                if declared > self.max_body_bytes:
                    await response(scope, receive, send)
                    return
                break

        # Content-Length can be absent (chunked upload) or wrong, so also count
        # the bytes actually received.
        received = 0
        exceeded = False
        response_started = False

        async def limited_receive() -> Message:
            nonlocal received, exceeded
            if exceeded:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_body_bytes:
                    # Stop feeding the app: it sees a disconnect, so it cannot
                    # buffer more. Whatever it answers is replaced below.
                    exceeded = True
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal response_started
            if exceeded:
                # Drop the app's own (error) response; ours is sent afterwards.
                return
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        await self.app(scope, limited_receive, guarded_send)

        if exceeded and not response_started:
            await response(scope, receive, send)
