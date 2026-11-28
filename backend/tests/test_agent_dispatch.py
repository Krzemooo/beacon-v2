"""Dispatch: queued -> sent -> accepted -> result, redelivery, expiry, and
one machine never seeing another's actions (PLAN-009 step 5)."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from beacon.agents import cli, dispatch
from beacon.agents.dispatch import DispatchRefused
from beacon.auth.principals import OWNER
from beacon.config import Settings
from beacon.db import create_engine, create_session_factory
from beacon.domain.agents import AgentActionKind
from beacon.errors import Invalid
from beacon.models import AgentAction, AuditEntry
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
            await asyncio.sleep(0.2)
            await first.close()
            second = await open_agent(server, token)
            again = await next_action(second)
            assert again["action_id"] == action_id  # re-sent, same id
            await answer(second, action_id, {"session_id": SESSION, "exit_code": 143})
            # A duplicate answer changes nothing.
            await answer(second, action_id, error=("internal", "late duplicate"))
            row = await dispatch.wait_result(sessions, action_id, 5)
            await asyncio.sleep(0.3)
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
            await asyncio.sleep(1.2)
            async with sessions() as db:
                assert await dispatch.expire_due(db, datetime.now(UTC)) == 1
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
        _, b_token = enroll(client, "machine-b")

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
            await asyncio.sleep(0.3)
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
