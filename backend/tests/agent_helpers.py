"""Helpers for the machine-agent tests: a real uvicorn server in a thread
and a scripted fake agent speaking the protocol with the ``websockets``
client. Real sockets, so the denial responses, close codes and the
NOTIFY path are the ones production uses."""

import asyncio
import json
import socket
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2 as httpx
import uvicorn
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from beacon.config import Settings
from beacon.main import create_app
from tests.conftest import PASSWORD

EXAMPLES = Path(__file__).resolve().parents[2] / "agent" / "protocol" / "examples"


def example(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((EXAMPLES / f"{name}.json").read_text())
    return data


def frame(kind: str, data: dict[str, Any]) -> str:
    return json.dumps(
        {
            "v": 1,
            "type": kind,
            "id": str(uuid.uuid4()),
            "ts": datetime.now(UTC).isoformat(),
            "data": data,
        }
    )


def hello_data(**overrides: Any) -> dict[str, Any]:
    data = example("hello")["data"]
    data["managed"] = []
    data.update(overrides)
    return data


class LiveServer:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.app = create_app(settings)
        config = uvicorn.Config(
            self.app, host="127.0.0.1", port=self.port, log_level="warning", ws_max_size=65536
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def ws_url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/api/agent/ws"

    def start(self) -> None:
        self.thread.start()
        deadline = time.monotonic() + 15
        while not self.server.started:
            if time.monotonic() > deadline or not self.thread.is_alive():
                raise RuntimeError("the test server did not start")
            time.sleep(0.02)

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(15)

    @contextmanager
    def client(self) -> Iterator[httpx.Client]:
        """A logged-in HTTP client."""
        with httpx.Client(base_url=self.url, timeout=10) as client:
            assert client.post("/api/auth/login", json={"password": PASSWORD}).status_code == 204
            yield client


@contextmanager
def live_server(settings: Settings) -> Iterator[LiveServer]:
    server = LiveServer(settings)
    server.start()
    try:
        yield server
    finally:
        server.stop()


def enroll(client: httpx.Client, name: str = "studio", *, enable: bool = True) -> tuple[str, str]:
    """Enroll a machine; returns (machine_id, bm_ token)."""
    enrollment = client.post("/api/enrollments").json()["token"]
    body = client.post("/enroll", json={"token": enrollment, "machine": name}).json()
    if enable:
        response = client.patch(f"/api/machines/{body['machine_id']}/agent", json={"enabled": True})
        assert response.status_code == 200, response.text
    return body["machine_id"], body["token"]


async def open_agent(
    server: LiveServer, token: str, hello: dict[str, Any] | None = None
) -> ClientConnection:
    """Connect as an agent, say hello, read the welcome."""
    ws = await connect(
        server.ws_url,
        additional_headers={"Authorization": f"Bearer {token}"},
        user_agent_header="beacon-agent/test",
    )
    await ws.send(frame("hello", hello or hello_data()))
    welcome = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert welcome["type"] == "welcome", welcome
    return ws


async def recv_json(ws: ClientConnection, seconds: float = 5) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(await asyncio.wait_for(ws.recv(), seconds))
    return data


async def close_code(ws: ClientConnection, seconds: float = 5) -> int | None:
    """Wait until the server closes ``ws``; its close code."""
    try:
        async with asyncio.timeout(seconds):
            async for _ in ws:
                pass
    except ConnectionClosed:
        pass
    except TimeoutError:
        return None
    return ws.close_code


async def next_action(ws: ClientConnection, seconds: float = 5) -> dict[str, Any]:
    """The next ``action`` frame's data (skipping anything else)."""
    async with asyncio.timeout(seconds):
        while True:
            message = json.loads(await ws.recv())
            if message["type"] == "action":
                data: dict[str, Any] = message["data"]
                return data


async def answer(
    ws: ClientConnection,
    action_id: str,
    result: dict[str, Any] | None = None,
    *,
    error: tuple[str, str] | None = None,
    ack: bool = True,
) -> None:
    """Ack an action and report its result (or an error)."""
    await ws.send(frame("action_ack", {"action_id": action_id, "accepted": ack}))
    if error is not None:
        data: dict[str, Any] = {
            "action_id": action_id,
            "ok": False,
            "error": {"code": error[0], "message": error[1]},
        }
    else:
        data = {"action_id": action_id, "ok": True, "result": result or {}}
    await ws.send(frame("action_result", data))
