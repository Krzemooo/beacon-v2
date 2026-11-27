import asyncio
from collections.abc import Iterator
from typing import Any

from fastapi.testclient import TestClient
from starlette.types import Message, Receive, Scope, Send

from beacon.config import Settings
from beacon.limits import BodyLimitMiddleware
from beacon.main import create_app
from tests.conftest import auth_for, make_event

LIMIT = 10_000


def _run(app: Any, headers: list[tuple[bytes, bytes]], chunks: list[bytes]) -> list[Message]:
    """Drive an ASGI app by hand; returns the messages it sent."""
    sent: list[Message] = []
    incoming = [
        {"type": "http.request", "body": c, "more_body": i < len(chunks) - 1}
        for i, c in enumerate(chunks)
    ]

    async def receive() -> Message:
        return incoming.pop(0) if incoming else {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(message)

    scope = {"type": "http", "method": "POST", "path": "/", "headers": headers}
    asyncio.run(BodyLimitMiddleware(app, LIMIT)(scope, receive, send))
    return sent


def _status(sent: list[Message]) -> int:
    return int(sent[0]["status"])


def test_declared_oversize_is_rejected_before_the_app_runs() -> None:
    called = False

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        nonlocal called
        called = True

    sent = _run(app, [(b"content-length", str(LIMIT + 1).encode())], [b"x"])
    assert _status(sent) == 413
    assert b"detail" in sent[1]["body"]
    assert not called


def test_streamed_oversize_without_content_length_is_rejected() -> None:
    read = 0

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        # A naive handler: buffer everything, then answer 200.
        nonlocal read
        while (message := await receive())["type"] == "http.request":
            read += len(message["body"])
            if not message.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    chunks = [b"x" * 4000] * 100  # 400 kB in total
    sent = _run(app, [], chunks)
    assert _status(sent) == 413
    assert len(sent) == 2  # exactly one response: ours
    assert read <= LIMIT, "the app must not be fed past the limit"


def test_lying_content_length_is_still_counted() -> None:
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        while (await receive())["type"] == "http.request":
            pass
        await send({"type": "http.response.start", "status": 400, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    sent = _run(app, [(b"content-length", b"5")], [b"x" * 4000] * 5)
    assert _status(sent) == 413


def test_streaming_responses_and_small_bodies_pass_through() -> None:
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        for part in (b"a", b"b", b"c"):
            await send({"type": "http.response.body", "body": part, "more_body": True})
        await send({"type": "http.response.body", "body": b""})

    sent = _run(app, [(b"content-length", b"2")], [b"hi"])
    assert [m.get("body") for m in sent[1:]] == [b"a", b"b", b"c", b""]


def _small_limit_client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings.model_copy(update={"max_body_bytes": LIMIT}))) as c:
        yield c


def test_oversized_event_is_413_and_normal_event_is_204(settings: Settings) -> None:
    for c in _small_limit_client(settings):
        big = make_event(message="x" * (LIMIT * 2))
        response = c.post("/events", json=big, headers=auth_for(big))
        assert response.status_code == 413
        assert "detail" in response.json()

        normal = make_event()
        assert c.post("/events", json=normal, headers=auth_for(normal)).status_code == 204


def test_oversized_login_and_chunked_bodies_are_413(settings: Settings) -> None:
    for c in _small_limit_client(settings):
        response = c.post("/api/auth/login", json={"password": "x" * (LIMIT * 2)})
        assert response.status_code == 413

        def chunks() -> Iterator[bytes]:  # a generator body is sent chunked
            for _ in range(20):
                yield b"x" * 1000

        assert c.post("/enroll", content=chunks()).status_code == 413


def test_stream_endpoint_is_unaffected(client: TestClient) -> None:
    # Not logged in: reaches the route and is refused by it, not by the limit.
    assert client.get("/api/stream").status_code == 401


def test_the_default_limit_fits_the_largest_legal_event(client: TestClient) -> None:
    event = make_event(
        message="\u0001" * 2000,  # escapes to 6 bytes per char in JSON
        tool_name="t" * 200,
        cwd="\u0001" * 4096,
        transcript=[{"role": "assistant", "text": "\u0001" * 4000}] * 40,
        tmux={"target": "t", "capture": "\u0001" * 4000},
    )
    assert client.post("/events", json=event, headers=auth_for(event)).status_code == 204
