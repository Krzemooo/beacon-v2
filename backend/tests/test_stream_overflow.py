"""A subscriber that stops reading is replaced by a single ``resync``.

``test_stream.py`` covers the queue on its own; these tests go through
``event_stream`` (what the browser sees) and through the real Listener.
"""

import asyncio
import contextlib
from collections.abc import AsyncGenerator

from beacon.api.stream import event_stream
from beacon.config import Settings
from beacon.db import create_engine, create_session_factory
from beacon.hub import Hub
from beacon.realtime.bus import Listener, notify

QUEUE_SIZE = 3
RESYNC_FRAME = 'event: resync\ndata: {"type":"resync"}\n\n'


def session_message(n: int) -> dict[str, object]:
    return {"type": "session", "session": {"session_id": f"s{n}"}}


def session_frame(n: int) -> str:
    return f'event: session\ndata: {{"type":"session","session":{{"session_id":"s{n}"}}}}\n\n'


async def open_stream(hub: Hub) -> AsyncGenerator[str]:
    """Start a stream and read its two opening frames, so it is subscribed."""
    stream = event_stream(hub)
    assert await anext(stream) == "retry: 3000\n\n"
    assert (await anext(stream)).startswith("event: hello\n")
    return stream


async def next_frame(stream: AsyncGenerator[str]) -> str:
    # A timeout turns a stuck stream into a failure instead of a hang.
    return await asyncio.wait_for(anext(stream), 3)


def test_an_overflowed_stream_yields_a_valid_resync_and_keeps_working() -> None:
    async def scenario() -> None:
        hub = Hub(queue_size=QUEUE_SIZE)
        stream = await open_stream(hub)
        # Nobody reads while QUEUE_SIZE + 1 distinct messages are published.
        for n in range(QUEUE_SIZE + 1):
            hub.publish(session_message(n))

        assert await next_frame(stream) == RESYNC_FRAME

        # No stuck state: later messages flow normally, and there is no
        # leftover frame between the resync and the new message.
        hub.publish(session_message(99))
        assert await next_frame(stream) == session_frame(99)
        await stream.aclose()

    asyncio.run(scenario())


def test_a_stream_overflowed_many_times_over_starts_with_a_resync() -> None:
    async def scenario() -> None:
        hub = Hub(queue_size=QUEUE_SIZE)
        stream = await open_stream(hub)
        for n in range(QUEUE_SIZE * 5 + 2):
            hub.publish(session_message(n))

        # Whatever else is queued behind it, the resync comes first, so the
        # panel reloads before it applies any message.
        assert await next_frame(stream) == RESYNC_FRAME
        await stream.aclose()

    asyncio.run(scenario())


def test_a_slow_subscriber_gets_a_resync_and_a_fast_one_every_message() -> None:
    async def scenario() -> None:
        hub = Hub(queue_size=QUEUE_SIZE)
        slow = await open_stream(hub)
        fast = await open_stream(hub)
        assert len(hub) == 2

        total = QUEUE_SIZE + 2
        fast_frames: list[str] = []
        for n in range(total):
            hub.publish(session_message(n))
            # The fast panel keeps up, so its queue never fills.
            fast_frames.append(await next_frame(fast))

        assert fast_frames == [session_frame(n) for n in range(total)]
        assert await next_frame(slow) == RESYNC_FRAME

        await slow.aclose()
        await fast.aclose()
        assert len(hub) == 0

    asyncio.run(scenario())


def test_closing_an_overflowed_stream_unsubscribes_it() -> None:
    async def scenario() -> None:
        hub = Hub(queue_size=QUEUE_SIZE)
        stream = await open_stream(hub)
        assert len(hub) == 1
        for n in range(QUEUE_SIZE + 1):
            hub.publish(session_message(n))
        assert len(hub) == 1, "an overflow must not drop the subscriber itself"

        await stream.aclose()  # what a client disconnect does
        assert len(hub) == 0

        hub.publish(session_message(0))  # nobody is left; must not raise

    asyncio.run(scenario())


def test_an_overflow_through_a_real_notify_reaches_the_stream_as_resync(
    settings: Settings,
) -> None:
    """Postgres NOTIFY -> Listener -> Hub -> event_stream, with a tiny hub."""

    async def scenario() -> None:
        hub = Hub(queue_size=2)
        listener_engine = create_engine(settings.database_url)
        publisher_engine = create_engine(settings.database_url)
        publisher = create_session_factory(publisher_engine)
        listener = Listener(
            settings.database_url,
            hub,
            create_session_factory(listener_engine),
            settings,
            check_seconds=0.5,
        )

        async def announce(n: int) -> None:
            async with publisher() as db:
                await notify(db, "ping", {"n": n})
                await db.commit()

        task = asyncio.create_task(listener.run())
        slow = None
        try:
            await asyncio.wait_for(listener.connected.wait(), timeout=5)
            slow = await open_stream(hub)
            with hub.subscribe() as fast:
                for n in range(5):
                    await announce(n)
                    # A reader that keeps up sees every NOTIFY in order. Each
                    # one has reached the hub (and so the slow queue) by then.
                    assert await asyncio.wait_for(fast.get(), 3) == {"type": "ping", "n": n}

            # The slow stream never read: it starts with the resync...
            assert await next_frame(slow) == RESYNC_FRAME

            # ...and still works afterwards, through the same real path.
            await announce(99)
            assert await next_frame(slow) == 'event: ping\ndata: {"type":"ping","n":99}\n\n'
        finally:
            if slow is not None:
                await slow.aclose()
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            await listener_engine.dispose()
            await publisher_engine.dispose()
        assert len(hub) == 0

    asyncio.run(scenario())
