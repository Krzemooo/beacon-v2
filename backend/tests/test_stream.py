import asyncio

from fastapi.testclient import TestClient

from beacon.api.stream import event_stream
from beacon.hub import Hub


def test_stream_requires_login(client: TestClient) -> None:
    assert client.get("/api/stream").status_code == 401


def test_stream_sends_hello_messages_and_heartbeats() -> None:
    async def scenario() -> list[str]:
        hub = Hub()
        stream = event_stream(hub, heartbeat=0.05)
        frames = [await anext(stream), await anext(stream)]  # retry + hello
        hub.publish({"type": "session", "session": {"session_id": "s1"}})
        frames.append(await anext(stream))
        frames.append(await anext(stream))  # nothing queued: a heartbeat
        await stream.aclose()  # what a client disconnect does
        assert len(hub) == 0, "closing the stream must unsubscribe it"
        return frames

    retry, hello, message, heartbeat = asyncio.run(scenario())
    assert retry == "retry: 3000\n\n"
    assert hello.startswith("event: hello\n")
    assert message == ('event: session\ndata: {"type":"session","session":{"session_id":"s1"}}\n\n')
    assert heartbeat.startswith("event: heartbeat\n")


def test_an_overflowing_queue_is_replaced_by_a_single_resync() -> None:
    hub = Hub(queue_size=2)
    with hub.subscribe() as queue:
        for n in range(3):
            hub.publish({"n": n})
        assert queue.qsize() == 1
        assert queue.get_nowait() == {"type": "resync"}
        # Room again: later messages flow normally.
        hub.publish({"n": 3})
        assert queue.get_nowait() == {"n": 3}
