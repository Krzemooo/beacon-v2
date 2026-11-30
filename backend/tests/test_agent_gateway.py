"""/api/agent/ws: who may connect, presence, and when Beacon hangs up
(PLAN-009 step 3). Against a real uvicorn server and a real WebSocket
client, so the HTTP denials and close codes are the production ones."""

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

from beacon.agents import gateway
from beacon.agents import protocol as proto
from beacon.agents.gateway import AgentGateway
from beacon.agents.registry import Connection
from beacon.config import Settings
from beacon.db import create_engine, create_session_factory
from tests.agent_helpers import (
    LiveServer,
    close_code,
    enroll,
    frame,
    hello_data,
    live_server,
    open_agent,
    recv_json,
)
from tests.board_helpers import fetch
from tests.conftest import enroll_machine


@pytest.fixture
def agent_settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"agent_enabled": True})


@pytest.fixture
def server(agent_settings: Settings) -> Iterator[LiveServer]:
    with live_server(agent_settings) as running:
        yield running


async def _status_of_upgrade(server: LiveServer, token: str | None) -> int:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        async with connect(server.ws_url, additional_headers=headers):
            return 101
    except InvalidStatus as exc:
        return exc.response.status_code


def _agent(server: LiveServer, machine_id: str) -> dict[str, object]:
    with server.client() as client:
        for machine in client.get("/api/machines").json():
            if machine["machine_id"] == machine_id:
                agent: dict[str, object] = machine["agent"]
                return agent
    raise AssertionError("no such machine")


def test_unknown_token_is_refused_before_the_upgrade(server: LiveServer) -> None:
    assert asyncio.run(_status_of_upgrade(server, None)) == 401
    assert asyncio.run(_status_of_upgrade(server, "bm_nope")) == 401


def test_a_machine_not_enabled_is_refused_with_403(server: LiveServer) -> None:
    with server.client() as client:
        machine_id, token = enroll(client, enable=False)
    assert asyncio.run(_status_of_upgrade(server, token)) == 403
    assert _agent(server, machine_id)["state"] == "not_installed"


def test_the_master_switch_refuses_every_agent(settings: Settings) -> None:
    with live_server(settings) as server:  # agent_enabled is False by default
        with server.client() as client:
            _, token = enroll(client)
        assert asyncio.run(_status_of_upgrade(server, token)) == 403


def test_connect_hello_welcome_and_presence(server: LiveServer) -> None:
    with server.client() as client:
        machine_id, token = enroll(client, "studio")

    async def scenario() -> None:
        ws = await open_agent(server, token)
        agent = _agent(server, machine_id)
        assert agent["state"] == "connected"
        assert agent["agent_version"] == "2.0.0"
        assert agent["platform"] == "darwin"
        assert agent["capabilities"]["interactive"] is True  # type: ignore[index]
        await ws.close()
        async with asyncio.timeout(5):
            while _agent(server, machine_id)["state"] != "offline":  # noqa: ASYNC110
                await asyncio.sleep(0.05)

    asyncio.run(scenario())


def test_the_welcome_names_the_machine(server: LiveServer) -> None:
    with server.client() as client:
        _, token = enroll(client, "studio")

    async def scenario() -> dict[str, object]:
        async with connect(
            server.ws_url, additional_headers={"Authorization": f"Bearer {token}"}
        ) as ws:
            await ws.send(frame("hello", hello_data()))
            return await recv_json(ws)

    welcome = asyncio.run(scenario())
    assert welcome["data"] == {"protocol": 1, "machine": "studio", "heartbeat_s": 30}


def test_a_newer_connection_supersedes_the_older(server: LiveServer) -> None:
    with server.client() as client:
        machine_id, token = enroll(client)

    async def scenario() -> int | None:
        first = await open_agent(server, token)
        second = await open_agent(server, token)
        code = await close_code(first)
        await asyncio.sleep(0.2)
        assert _agent(server, machine_id)["state"] == "connected"  # the second
        await second.close()
        return code

    assert asyncio.run(scenario()) == 4409


def test_revoking_closes_the_socket_within_two_seconds(server: LiveServer) -> None:
    with server.client() as client:
        machine_id, token = enroll(client)

    async def scenario() -> int | None:
        ws = await open_agent(server, token)
        with server.client() as client:
            client.post(f"/api/machines/{machine_id}/revoke")
        # None when the socket is still open after two seconds.
        return await close_code(ws, seconds=2)

    assert asyncio.run(scenario()) == 4401
    # And the revoked token cannot come back.
    assert asyncio.run(_status_of_upgrade(server, token)) == 401


def test_disabling_closes_the_socket(server: LiveServer) -> None:
    with server.client() as client:
        machine_id, token = enroll(client)

    async def scenario() -> int | None:
        ws = await open_agent(server, token)
        with server.client() as client:
            client.patch(f"/api/machines/{machine_id}/agent", json={"enabled": False})
        return await close_code(ws, seconds=2)

    assert asyncio.run(scenario()) == 4403
    assert asyncio.run(_status_of_upgrade(server, token)) == 403
    assert _agent(server, machine_id)["close_code"] == 4403


@pytest.mark.parametrize(
    ("first_frame", "code"),
    [
        (frame("heartbeat", {"managed_running": 0}), 4400),
        ("not json", 4400),
        (frame("hello", hello_data(protocols=[7])), 4426),
        (frame("hello", hello_data(platform="plan9")), 4400),
    ],
)
def test_a_bad_hello_is_closed(server: LiveServer, first_frame: str, code: int) -> None:
    with server.client() as client:
        _, token = enroll(client)

    async def scenario() -> int | None:
        ws = await connect(server.ws_url, additional_headers={"Authorization": f"Bearer {token}"})
        await ws.send(first_frame)
        return await close_code(ws)

    assert asyncio.run(scenario()) == code


def test_an_unknown_message_after_hello_is_a_protocol_error(server: LiveServer) -> None:
    with server.client() as client:
        _, token = enroll(client)

    async def scenario() -> int | None:
        ws = await open_agent(server, token)
        await ws.send(frame("run_command", {"command": "id"}))
        return await close_code(ws)

    assert asyncio.run(scenario()) == 4400


def test_presence_changes_are_published_on_the_stream(server: LiveServer) -> None:
    """Connecting publishes an `agent` message on the panel stream."""
    with server.client() as client:
        _, token = enroll(client)

    async def scenario() -> list[str]:
        import httpx2

        seen: list[str] = []
        async with httpx2.AsyncClient(base_url=server.url, timeout=10) as http:
            await http.post("/api/auth/login", json={"password": "correct horse battery staple"})
            async with http.stream("GET", "/api/stream") as stream:
                ws = None
                async for line in stream.aiter_lines():
                    if line.startswith("event: hello") and ws is None:
                        ws = await open_agent(server, token)
                    if line.startswith("event: "):
                        seen.append(line.removeprefix("event: "))
                    if "agent" in seen:
                        break
                assert ws is not None
                await ws.close()
        return seen

    assert "agent" in asyncio.run(asyncio.wait_for(scenario(), 10))


def test_an_agent_that_floods_the_server_is_closed(
    server: LiveServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gateway, "MAX_MESSAGES_PER_MINUTE", 5)
    with server.client() as client:
        _, token = enroll(client)

    async def scenario() -> int | None:
        ws = await open_agent(server, token)
        for _ in range(6):
            await ws.send(frame("heartbeat", {"managed_running": 0}))
        return await close_code(ws)

    assert asyncio.run(scenario()) == 4429


def test_a_disable_that_lands_while_the_agent_connects_still_closes_it(
    server: LiveServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its close notice went out before the socket was registered; the
    gateway checks again once it is, instead of waiting for a heartbeat."""
    with server.client() as client:
        machine_id, token = enroll(client)
    record_connect = AgentGateway._record_connect

    async def disable_meanwhile(self: AgentGateway, *args: Any, **kwargs: Any) -> None:
        await record_connect(self, *args, **kwargs)
        # A disable committed now: its NOTIFY found no socket to close.
        async with self.sessions() as db:
            await db.execute(
                text("UPDATE machines SET agent_enabled = false WHERE machine_id = :id"),
                {"id": machine_id},
            )
            await db.commit()

    monkeypatch.setattr(AgentGateway, "_record_connect", disable_meanwhile)

    async def scenario() -> int | None:
        ws = await connect(server.ws_url, additional_headers={"Authorization": f"Bearer {token}"})
        await ws.send(frame("hello", hello_data()))
        return await close_code(ws)

    assert asyncio.run(scenario()) == 4403


def test_the_newer_connection_keeps_the_presence_row(
    user_client: TestClient, agent_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two connects of one machine whose writes commit out of order."""
    enroll_machine(user_client)
    machine_id = user_client.get("/api/machines").json()[0]["machine_id"]
    hello = proto.Hello.model_validate(hello_data())
    newer_at = datetime(2026, 11, 28, 12, 0, 5, tzinfo=UTC)

    async def scenario() -> None:
        engine = create_engine(agent_settings.database_url)
        try:
            agents = AgentGateway(create_session_factory(engine), agent_settings)
            for conn_id, at in [("newer", newer_at), ("older", newer_at - timedelta(seconds=5))]:
                monkeypatch.setattr(gateway, "utcnow", lambda at=at: at)
                conn = Connection(
                    machine_id=machine_id,
                    machine_name="mac-mini",
                    conn_id=conn_id,
                    websocket=None,  # type: ignore[arg-type]  # never touched here
                    platform="darwin",
                    capabilities={},
                )
                await agents._record_connect(conn, hello, 1)
        finally:
            await engine.dispose()

    asyncio.run(scenario())
    rows = fetch(agent_settings, "SELECT conn_id FROM agent_connections")
    assert [r.conn_id for r in rows] == ["newer"]


def test_connects_and_takeovers_are_audited(server: LiveServer) -> None:
    with server.client() as client:
        machine_id, token = enroll(client)

    async def scenario() -> None:
        first = await open_agent(server, token)
        second = await open_agent(server, token)
        assert await close_code(first) == 4409
        await second.close()

    asyncio.run(scenario())
    with server.client() as client:
        audit = client.get("/api/audit").json()
    rows = [
        (e["action"], e["actor_kind"], e["target"])
        for e in audit
        if e["action"].startswith("agent.")
    ]
    assert sorted(rows) == [
        ("agent.connect", "machine", machine_id),
        ("agent.connect", "machine", machine_id),
        ("agent.superseded", "machine", machine_id),
    ]


def test_what_an_agent_says_about_itself_is_quoted_in_the_log(
    server: LiveServer, caplog: pytest.LogCaptureFixture
) -> None:
    with server.client() as client:
        _, token = enroll(client)
    caplog.set_level("INFO", logger="beacon.agents.gateway")

    async def scenario() -> None:
        ws = await open_agent(server, token, hello_data(agent_version="2.0\nforged line"))
        await ws.close()

    asyncio.run(scenario())
    connected = [r.getMessage() for r in caplog.records if "connected (version" in r.getMessage()]
    assert connected and all("\n" not in line for line in connected)
    assert "'2.0\\nforged line'" in connected[0]
