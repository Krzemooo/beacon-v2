"""Dispatch: queued -> sent -> accepted -> result, redelivery, expiry, and
one machine never seeing another's actions (PLAN-009 step 5)."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.websockets import WebSocketState
from websockets.asyncio.client import ClientConnection

from beacon.agents import cli, dispatch
from beacon.agents import registry as registry_module
from beacon.agents.dispatch import DispatchRefused
from beacon.agents.registry import Connection, Registry
from beacon.auth.principals import OWNER, Principal
from beacon.config import Settings
from beacon.db import create_engine, create_session_factory
from beacon.domain.agents import AgentActionKind
from beacon.errors import Invalid
from beacon.models import AgentAction, AuditEntry, Machine
from tests.agent_helpers import (
    LiveServer,
    answer,
    enroll,
    frame,
    hello_data,
    live_server,
    next_action,
    open_agent,
)
from tests.ai_helpers import execute
from tests.board_helpers import fetch
from tests.conftest import enroll_machine

SESSION = "3f0c2a8e-5b7d-4c1e-9a6f-0d1e2f3a4b5c"


@pytest.fixture
def agent_settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"agent_enabled": True})


@pytest.fixture
def server(agent_settings: Settings) -> Iterator[LiveServer]:
    with live_server(agent_settings) as running:
        yield running


@asynccontextmanager
async def db_sessions(settings: Settings) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_engine(settings.database_url)
    try:
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


async def _dispatch(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    machine_id: str,
    kind: AgentActionKind,
    params: dict[str, Any] | None = None,
    **kwargs: Any,
) -> str:
    async with sessions() as db:
        row = await dispatch.dispatch(
            db, machine_id, kind, params or {}, actor=OWNER, settings=settings, **kwargs
        )
        await db.commit()
        return row.action_id


async def _until_state(
    sessions: async_sessionmaker[AsyncSession], action_id: str, state: str
) -> None:
    async with asyncio.timeout(5):
        while True:
            async with sessions() as db:
                if (await db.get_one(AgentAction, action_id)).state == state:
                    return
            await asyncio.sleep(0.02)


async def _round_trip(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    machine_id: str,
    ws: ClientConnection,
) -> None:
    """Dispatch a list_sessions to ``ws``'s machine and answer it: everything
    that socket sent before has been handled once this returns."""
    action_id = await _dispatch(sessions, settings, machine_id, AgentActionKind.LIST_SESSIONS)
    assert (await next_action(ws))["action_id"] == action_id
    await answer(ws, action_id, {"sessions": []})
    assert (await dispatch.wait_result(sessions, action_id, 5)).state == "succeeded"


def test_list_sessions_round_trip(server: LiveServer, agent_settings: Settings) -> None:
    with server.client() as client:
        machine_id, token = enroll(client)

    async def scenario() -> AgentAction:
        ws = await open_agent(server, token)
        async with db_sessions(agent_settings) as sessions:
            action_id = await _dispatch(
                sessions, agent_settings, machine_id, AgentActionKind.LIST_SESSIONS
            )
            action = await next_action(ws)
            assert action["action_id"] == action_id
            assert action["kind"] == "list_sessions" and action["params"] == {}
            await answer(ws, action_id, {"sessions": []})
            row = await dispatch.wait_result(sessions, action_id, 5)
            await ws.close()
            return row

    row = asyncio.run(scenario())
    assert row.state == "succeeded" and row.result == {"sessions": []}
    assert row.sent_at is not None and row.finished_at is not None
    with server.client() as client:
        listed = client.get(f"/api/machines/{machine_id}/agent/actions").json()
        audit = client.get("/api/audit").json()
    assert [a["state"] for a in listed] == ["succeeded"]
    kinds = {(e["action"], e["actor_kind"]) for e in audit}
    assert ("agent.dispatch", "human") in kinds
    assert ("agent.result", "machine") in kinds


def test_refusals_before_anything_is_sent(server: LiveServer, agent_settings: Settings) -> None:
    with server.client() as client:
        offline_id, _ = enroll(client, "offline")
        disabled_id, _ = enroll(client, "disabled", enable=False)
        windows_id, windows_token = enroll(client, "windows")

    async def scenario() -> None:
        ws = await open_agent(
            server,
            windows_token,
            hello_data(
                platform="win32",
                capabilities={"headless": True, "interactive": False, "resume": True},
            ),
        )
        async with db_sessions(agent_settings) as sessions:
            for machine_id, kind, params, words in [
                (offline_id, AgentActionKind.LIST_SESSIONS, {}, "no agent connected"),
                (disabled_id, AgentActionKind.LIST_SESSIONS, {}, "not enabled"),
                (
                    windows_id,
                    AgentActionKind.START_SESSION,
                    {"mode": "interactive", "cwd": "C:\\src"},
                    "cannot start interactive",
                ),
            ]:
                with pytest.raises(DispatchRefused, match=words):
                    await _dispatch(sessions, agent_settings, machine_id, kind, params)
            with pytest.raises(Invalid, match="permission_mode"):
                await _dispatch(
                    sessions,
                    agent_settings,
                    windows_id,
                    AgentActionKind.START_SESSION,
                    {"mode": "headless", "cwd": "/w", "prompt": "x", "permission_mode": "yolo"},
                )
            off = agent_settings.model_copy(update={"agent_enabled": False})
            with pytest.raises(DispatchRefused, match="BEACON_AGENT_ENABLED"):
                await _dispatch(sessions, off, windows_id, AgentActionKind.LIST_SESSIONS)
            async with sessions() as db:
                assert (await db.scalars(select(AgentAction))).all() == []
        await ws.close()

    asyncio.run(scenario())


def test_redelivery_after_a_reconnect_runs_once(
    server: LiveServer, agent_settings: Settings
) -> None:
    with server.client() as client:
        machine_id, token = enroll(client)

    async def scenario() -> tuple[AgentAction, int]:
        first = await open_agent(server, token)
        async with db_sessions(agent_settings) as sessions:
            action_id = await _dispatch(
                sessions,
                agent_settings,
                machine_id,
                AgentActionKind.STOP_SESSION,
                {"session_id": SESSION},
            )
            seen = await next_action(first)
            assert seen["action_id"] == action_id
            # Acked but no result, then the connection drops.
            await first.send(frame("action_ack", {"action_id": action_id, "accepted": True}))
            await _until_state(sessions, action_id, "accepted")
            await first.close()
            second = await open_agent(server, token)
            again = await next_action(second)
            assert again["action_id"] == action_id  # re-sent, same id
            await answer(second, action_id, {"session_id": SESSION, "exit_code": 143})
            # A duplicate answer changes nothing.
            await answer(second, action_id, error=("internal", "late duplicate"))
            row = await dispatch.wait_result(sessions, action_id, 5)
            # Messages from one socket are handled in order: once a later
            # action is answered, the duplicate before it has been handled.
            await _round_trip(sessions, agent_settings, machine_id, second)
            async with sessions() as db:
                results = await db.scalars(
                    select(AuditEntry).where(
                        AuditEntry.action == "agent.result", AuditEntry.target == action_id
                    )
                )
                count = len(results.all())
            await second.close()
            return row, count

    row, results = asyncio.run(scenario())
    assert row.state == "succeeded" and row.result == {"session_id": SESSION, "exit_code": 143}
    assert results == 1


def test_expiry_of_an_undelivered_action(server: LiveServer, agent_settings: Settings) -> None:
    with server.client() as client:
        machine_id, token = enroll(client)

    async def scenario() -> tuple[AgentAction, bool]:
        ws = await open_agent(server, token)
        async with db_sessions(agent_settings) as sessions:
            action_id = await _dispatch(
                sessions,
                agent_settings,
                machine_id,
                AgentActionKind.LIST_SESSIONS,
                ttl=timedelta(seconds=1),
            )
            await next_action(ws)  # delivered, never answered
            await ws.close()
            async with sessions() as db:
                later = datetime.now(UTC) + timedelta(seconds=2)  # past the 1 s expiry
                assert await dispatch.expire_due(db, later) == 1
                await db.commit()
            row = await dispatch.wait_result(sessions, action_id, 1)
            again = await open_agent(server, token)
            try:
                await next_action(again, 0.5)
                resent = True
            except TimeoutError:
                resent = False
            await again.close()
            return row, resent

    row, resent = asyncio.run(scenario())
    assert row.state == "expired" and row.error_message == "no result from the agent"
    assert not resent


def test_one_machine_never_sees_or_answers_another_machines_actions(
    server: LiveServer, agent_settings: Settings
) -> None:
    with server.client() as client:
        a_id, a_token = enroll(client, "machine-a")
        b_id, b_token = enroll(client, "machine-b")

    async def scenario() -> AgentAction:
        a = await open_agent(server, a_token)
        b = await open_agent(server, b_token)
        async with db_sessions(agent_settings) as sessions:
            action_id = await _dispatch(
                sessions, agent_settings, a_id, AgentActionKind.LIST_SESSIONS
            )
            with pytest.raises(TimeoutError):
                await next_action(b, 0.5)
            await next_action(a)
            # B tries to answer A's action: ignored.
            await answer(b, action_id, {"sessions": [{"forged": True}]})
            await _round_trip(sessions, agent_settings, b_id, b)  # B's forgery is handled
            async with sessions() as db:
                assert (await db.get_one(AgentAction, action_id)).state == "sent"
            await answer(a, action_id, {"sessions": []})
            row = await dispatch.wait_result(sessions, action_id, 5)
        await a.close()
        await b.close()
        return row

    row = asyncio.run(scenario())
    assert row.result == {"sessions": []}


def test_a_refusal_is_rejected_and_a_failure_failed(
    server: LiveServer, agent_settings: Settings
) -> None:
    with server.client() as client:
        machine_id, token = enroll(client)

    async def scenario() -> tuple[AgentAction, AgentAction]:
        ws = await open_agent(server, token)
        params = {"mode": "headless", "cwd": "/etc", "prompt": "x"}
        async with db_sessions(agent_settings) as sessions:
            refused_id = await _dispatch(
                sessions, agent_settings, machine_id, AgentActionKind.START_SESSION, params
            )
            await next_action(ws)
            await answer(ws, refused_id, error=("cwd_not_allowed", "/etc"), ack=False)
            refused = await dispatch.wait_result(sessions, refused_id, 5)
            failed_id = await _dispatch(
                sessions,
                agent_settings,
                machine_id,
                AgentActionKind.STOP_SESSION,
                {"session_id": SESSION},
            )
            await next_action(ws)
            await answer(ws, failed_id, error=("not_managed", "not ours"))
            failed = await dispatch.wait_result(sessions, failed_id, 5)
        await ws.close()
        return refused, failed

    refused, failed = asyncio.run(scenario())
    assert (refused.state, refused.error_code) == ("rejected", "cwd_not_allowed")
    assert (failed.state, failed.error_code) == ("failed", "not_managed")


def test_disabling_drops_what_is_still_queued(server: LiveServer, agent_settings: Settings):
    with server.client() as client:
        machine_id, token = enroll(client)

    async def scenario() -> AgentAction:
        ws = await open_agent(server, token)
        async with db_sessions(agent_settings) as sessions:
            action_id = await _dispatch(
                sessions, agent_settings, machine_id, AgentActionKind.LIST_SESSIONS
            )
            await next_action(ws)
            with server.client() as client:
                client.patch(f"/api/machines/{machine_id}/agent", json={"enabled": False})
            async with sessions() as db:
                return await db.get_one(AgentAction, action_id)

    row = asyncio.run(scenario())
    assert row.state == "expired"
    assert row.error_message == "the machine's agent was disabled or revoked"
    with server.client() as client:
        audit = client.get("/api/audit").json()
    assert [e["target"] for e in audit if e["action"] == "agent.expired"] == [row.action_id]


def test_the_cli_dispatches_as_human_cli(
    server: LiveServer, agent_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: agent_settings)
    with server.client() as client:
        machine_id, token = enroll(client, "studio")

    async def scenario() -> int:
        ws = await open_agent(server, token)

        async def agent_side() -> None:
            action = await next_action(ws)
            await answer(ws, action["action_id"], {"sessions": []})

        responder = asyncio.create_task(agent_side())
        code = await cli.run("studio", AgentActionKind.LIST_SESSIONS, {}, 5)
        await responder
        await ws.close()
        return code

    assert asyncio.run(scenario()) == 0
    with server.client() as client:
        audit = client.get("/api/audit").json()
    assert any(e["action"] == "agent.dispatch" and e["actor_id"] == "cli" for e in audit)
    assert machine_id


class _Socket:
    """An agent's socket, for the delivery tests: it records frames, and
    ``stuck`` makes a send hang the way it does when the agent has stopped
    reading."""

    def __init__(self, *, stuck: bool = False) -> None:
        self.frames: list[str] = []
        self.writing = asyncio.Event()
        self.release = asyncio.Event()
        if not stuck:
            self.release.set()
        self.application_state = WebSocketState.CONNECTED
        self.closed_with: int | None = None

    async def send_text(self, text: str) -> None:
        self.frames.append(text)
        self.writing.set()
        await self.release.wait()

    async def close(self, code: int, reason: str = "") -> None:
        self.closed_with = code
        self.application_state = WebSocketState.DISCONNECTED


def _machine(client: TestClient) -> str:
    """An enrolled machine with its agent switched on."""
    enroll_machine(client)
    machine_id: str = client.get("/api/machines").json()[0]["machine_id"]
    assert client.patch(f"/api/machines/{machine_id}/agent", json={"enabled": True}).is_success
    return machine_id


def _connection(machine_id: str, socket: _Socket) -> Connection:
    return Connection(
        machine_id=machine_id,
        machine_name="mac-mini",
        conn_id="c-1",
        websocket=socket,  # type: ignore[arg-type]  # a stand-in with the two methods used
        platform="linux",
        capabilities={},
    )


async def _store(
    sessions: async_sessionmaker[AsyncSession], machine_id: str, *, state: str, expires_in: float
) -> str:
    now = datetime.now(UTC)
    row = AgentAction(
        action_id=str(uuid.uuid4()),
        machine_id=machine_id,
        kind="list_sessions",
        params={},
        params_digest="",
        actor_kind="human",
        actor_id="owner",
        state=state,
        created_at=now,
        expires_at=now + timedelta(seconds=expires_in),
    )
    async with sessions() as db:
        db.add(row)
        await db.commit()
    return row.action_id


def test_no_transaction_waits_on_an_agents_socket(
    user_client: TestClient, settings: Settings
) -> None:
    machine_id = _machine(user_client)

    async def scenario() -> str:
        async with db_sessions(settings) as sessions:
            action_id = await _store(sessions, machine_id, state="queued", expires_in=60)
            socket = _Socket(stuck=True)
            registry = Registry()
            registry.add(_connection(machine_id, socket))
            delivery = asyncio.create_task(dispatch.deliver(sessions, registry, action_id))
            await asyncio.wait_for(socket.writing.wait(), 5)
            async with sessions() as db:
                # NOWAIT fails at once if the delivery still held the row.
                row = await db.scalar(
                    select(AgentAction)
                    .where(AgentAction.action_id == action_id)
                    .with_for_update(nowait=True)
                )
                assert row is not None
                state = row.state
            socket.release.set()
            await delivery
            return state

    assert asyncio.run(scenario()) == "sent"


def test_an_agent_that_stops_reading_is_closed(
    user_client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(registry_module, "SEND_TIMEOUT_SECONDS", 0.05)
    machine_id = _machine(user_client)

    async def scenario() -> tuple[int | None, str]:
        async with db_sessions(settings) as sessions:
            action_id = await _store(sessions, machine_id, state="queued", expires_in=60)
            socket = _Socket(stuck=True)
            registry = Registry()
            registry.add(_connection(machine_id, socket))
            with pytest.raises(TimeoutError):
                await dispatch.deliver(sessions, registry, action_id)
            async with sessions() as db:
                row = await db.get_one(AgentAction, action_id)
            return socket.closed_with, row.state

    closed_with, state = asyncio.run(scenario())
    assert closed_with == 1001
    assert state == "sent"  # and sent again when the agent reconnects


def test_an_accepted_action_is_sent_again_after_its_expiry_not_expired(
    user_client: TestClient, settings: Settings
) -> None:
    """The agent answers a repeat from its own record; expiring it here
    would throw away the result of something that ran."""
    machine_id = _machine(user_client)

    async def scenario() -> tuple[int, str]:
        async with db_sessions(settings) as sessions:
            action_id = await _store(sessions, machine_id, state="accepted", expires_in=-5)
            socket = _Socket()
            await dispatch.deliver_to(sessions, _connection(machine_id, socket))
            async with sessions() as db:
                row = await db.get_one(AgentAction, action_id)
            return len(socket.frames), row.state

    assert asyncio.run(scenario()) == (1, "accepted")


def test_re_enrolling_a_name_drops_what_was_queued_for_the_old_machine(
    user_client: TestClient, settings: Settings
) -> None:
    old_id = _machine(user_client)

    async def queue() -> str:
        async with db_sessions(settings) as sessions:
            return await _store(sessions, old_id, state="queued", expires_in=60)

    action_id = asyncio.run(queue())
    enroll_machine(user_client)  # the same name again: the old machine is retired

    rows = fetch(settings, "SELECT state FROM agent_actions WHERE action_id = :id", id=action_id)
    assert [r.state for r in rows] == ["expired"]


def test_only_a_person_may_allow_an_unlimited_tool(
    server: LiveServer, agent_settings: Settings
) -> None:
    with server.client() as client:
        machine_id, token = enroll(client)
    params = {"mode": "headless", "cwd": "/w", "prompt": "x", "allowed_tools": ["Read", "Bash"]}
    chat = Principal(kind="orchestrator", id="chat")

    async def scenario() -> int:
        ws = await open_agent(server, token)
        async with db_sessions(agent_settings) as sessions:
            async with sessions() as db:
                with pytest.raises(Invalid, match="only a person"):
                    await dispatch.dispatch(
                        db, machine_id, AgentActionKind.START_SESSION, params,
                        actor=chat, settings=agent_settings,
                    )  # fmt: skip
            await _dispatch(
                sessions, agent_settings, machine_id, AgentActionKind.START_SESSION, params
            )
            async with sessions() as db:
                count = len((await db.scalars(select(AgentAction))).all())
        await ws.close()
        return count

    assert asyncio.run(scenario()) == 1  # the operator's own dispatch only


def test_a_session_exit_is_applied_once(server: LiveServer, agent_settings: Settings) -> None:
    with server.client() as client:
        machine_id, token = enroll(client)

    async def scenario() -> int:
        ws = await open_agent(server, token)
        async with db_sessions(agent_settings) as sessions:
            action_id = await _dispatch(
                sessions, agent_settings, machine_id, AgentActionKind.START_SESSION,
                {"mode": "headless", "cwd": "/w", "prompt": "x"},
            )  # fmt: skip
            await next_action(ws)
            await answer(ws, action_id, {"session_id": SESSION, "mode": "headless"})
            await dispatch.wait_result(sessions, action_id, 5)
            for _ in range(3):  # the agent re-sends an exit it could not deliver
                await ws.send(frame("session_exited", {"session_id": SESSION, "exit_code": 0}))
            await _round_trip(sessions, agent_settings, machine_id, ws)
            async with sessions() as db:
                rows = await db.scalars(
                    select(AuditEntry).where(AuditEntry.action == "agent.session_exited")
                )
                count = len(rows.all())
        await ws.close()
        return count

    assert asyncio.run(scenario()) == 1


def test_a_late_result_leaves_an_expired_action_expired(
    user_client: TestClient, settings: Settings
) -> None:
    from beacon.agents import protocol as proto

    machine_id = _machine(user_client)

    async def scenario() -> tuple[str, list[str]]:
        async with db_sessions(settings) as sessions:
            action_id = await _store(sessions, machine_id, state="sent", expires_in=-5)
            async with sessions() as db:
                assert await dispatch.expire_due(db, datetime.now(UTC)) == 1
                await db.commit()
            late = proto.ActionResult(action_id=action_id, ok=True, result={"sessions": []})
            await dispatch.apply_result(sessions, _connection(machine_id, _Socket()), late)
            async with sessions() as db:
                row = await db.get_one(AgentAction, action_id)
                audit = await db.scalars(
                    select(AuditEntry.action).where(AuditEntry.target == action_id)
                )
                return row.state, sorted(audit.all())

    state, audit = asyncio.run(scenario())
    assert state == "expired"
    assert audit == ["agent.expired", "agent.late_result"]


def test_an_action_of_a_disabled_machine_is_not_sent(
    user_client: TestClient, settings: Settings
) -> None:
    machine_id = _machine(user_client)

    async def scenario() -> tuple[int, str]:
        async with db_sessions(settings) as sessions:
            action_id = await _store(sessions, machine_id, state="queued", expires_in=60)
            # Disabled behind the API's back: no expiry ran for it.
            async with sessions() as db:
                (await db.get_one(Machine, machine_id)).agent_enabled = False
                await db.commit()
            socket = _Socket()
            await dispatch.deliver_to(sessions, _connection(machine_id, socket))
            async with sessions() as db:
                return len(socket.frames), (await db.get_one(AgentAction, action_id)).state

    assert asyncio.run(scenario()) == (0, "expired")


def test_an_action_queued_while_the_machine_is_disabled_is_dropped(
    user_client: TestClient, settings: Settings
) -> None:
    """The dispatch and the disable race: the disable waits for the dispatch
    to commit, then finds and expires its action."""
    machine_id = _machine(user_client)
    agent_settings = settings.model_copy(update={"agent_enabled": True})
    execute(
        settings,
        "INSERT INTO agent_connections (machine_id, conn_id, connected_at, last_heartbeat_at, "
        "agent_version, protocol_version, platform, capabilities) "
        "VALUES (:id, 'c', now(), now(), 't', 1, 'linux', '{}')",
        id=machine_id,
    )

    async def blocked(sessions: async_sessionmaker[AsyncSession]) -> bool:
        async with sessions() as db:
            waiting = await db.scalar(
                text("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'")
            )
            return bool(waiting)

    async def scenario() -> tuple[int, str]:
        async with db_sessions(agent_settings) as sessions:
            async with sessions() as db:
                row = await dispatch.dispatch(
                    db, machine_id, AgentActionKind.LIST_SESSIONS, {},
                    actor=OWNER, settings=agent_settings,
                )  # fmt: skip
                disabling = asyncio.ensure_future(
                    asyncio.to_thread(
                        user_client.patch,
                        f"/api/machines/{machine_id}/agent",
                        json={"enabled": False},
                    )
                )
                async with asyncio.timeout(10):
                    while not disabling.done() and not await blocked(sessions):  # noqa: ASYNC110
                        await asyncio.sleep(0.02)
                await db.commit()
                action_id = row.action_id
            response = await disabling
            async with sessions() as db:
                return response.status_code, (await db.get_one(AgentAction, action_id)).state

    assert asyncio.run(scenario()) == (200, "expired")
