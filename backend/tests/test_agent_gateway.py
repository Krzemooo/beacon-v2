"""/api/agent/ws: who may connect, presence, and when Beacon hangs up
(PLAN-009 step 3). Against a real uvicorn server and a real WebSocket
client, so the HTTP denials and close codes are the production ones."""

import asyncio
import time
from collections.abc import Iterator

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

from beacon.config import Settings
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
        await asyncio.sleep(0.3)
        assert _agent(server, machine_id)["state"] == "offline"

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

    async def scenario() -> tuple[int | None, float]:
        ws = await open_agent(server, token)
        started = time.monotonic()
        with server.client() as client:
            client.post(f"/api/machines/{machine_id}/revoke")
        code = await close_code(ws, seconds=2)
        return code, time.monotonic() - started

    code, took = asyncio.run(scenario())
    assert code == 4401 and took < 2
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
