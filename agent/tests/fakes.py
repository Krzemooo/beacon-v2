"""Test doubles: a fake Beacon (a websockets server on loopback, in tests
only; the agent itself never listens) and a config in a temp directory."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from pathlib import Path
from typing import Any

from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.datastructures import Headers
from websockets.http11 import Request, Response

from beacon_agent import config as agent_config
from beacon_agent.actionlog import ActionLog
from beacon_agent.actions.base import Executor
from beacon_agent.config import Config
from beacon_agent.connection import Agent

TOKEN = "bm_test-token"


def make_config(tmp_path: Path, port: int = 1, **values: Any) -> Config:
    token = tmp_path / "token"
    token.write_text(TOKEN + "\n")
    home = tmp_path / "agent"
    home.mkdir(exist_ok=True)
    base: dict[str, Any] = {
        "beacon_url": f"http://127.0.0.1:{port}",
        "token_file": str(token),
        "allowed_roots": [],
    }
    base.update(values)
    path = home / "config.toml"
    path.write_text(agent_config.render(base))
    return agent_config.load(path, env={})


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


def action(kind: str, params: dict[str, Any], *, action_id: str | None = None, ttl: float = 60):
    expires = datetime.now(UTC) + timedelta(seconds=ttl)
    return frame(
        "action",
        {
            "action_id": action_id or str(uuid.uuid4()),
            "kind": kind,
            "expires_at": expires.isoformat(),
            "params": params,
        },
    )


Script = Callable[["FakeBeacon", ServerConnection], Awaitable[None]]


class FakeBeacon:
    """Accepts agents and runs ``script`` for each connection, after the
    hello/welcome exchange. ``refuse`` makes it answer the upgrade with an
    HTTP status instead."""

    def __init__(self, script: Script | None = None) -> None:
        self.script = script
        self.refuse: int | None = None
        self.hellos: list[dict[str, Any]] = []
        self.received: list[dict[str, Any]] = []
        self.connections = 0
        self.attempts = 0
        self.headers: list[Headers] = []
        self.server: Server | None = None
        self.port = 0
        self.message = asyncio.Event()

    async def __aenter__(self) -> FakeBeacon:
        self.server = await serve(
            self._handler, "127.0.0.1", 0, process_request=self._process_request
        )
        self.port = next(iter(self.server.sockets)).getsockname()[1]
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self.server is not None
        self.server.close()
        await self.server.wait_closed()

    def _process_request(self, connection: ServerConnection, request: Request) -> Response | None:
        self.attempts += 1
        self.headers.append(request.headers)
        if self.refuse is not None:
            return connection.respond(HTTPStatus(self.refuse), "refused\n")
        return None

    async def _handler(self, ws: ServerConnection) -> None:
        self.connections += 1
        hello = json.loads(await ws.recv())
        self.hellos.append(hello)
        await ws.send(frame("welcome", {"protocol": 1, "machine": "studio", "heartbeat_s": 30}))
        if self.script is not None:
            await self.script(self, ws)

    async def collect(self, ws: ServerConnection) -> None:
        """Record everything the agent sends until it hangs up."""
        async for raw in ws:
            self.received.append(json.loads(raw))
            self.message.set()

    async def wait_for(self, predicate: Callable[[dict[str, Any]], bool], seconds: float = 5):
        async with asyncio.timeout(seconds):
            while True:
                for item in self.received:
                    if predicate(item):
                        return item
                self.message.clear()
                await self.message.wait()


def make_agent(cfg: Config, executor: Executor | None = None, **kwargs: Any) -> Agent:
    return Agent(
        cfg,
        executor or Executor(),
        ActionLog(cfg.log_file, cfg.results_file),
        token=cfg.read_token(),
        **kwargs,
    )
