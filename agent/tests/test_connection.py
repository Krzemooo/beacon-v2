"""The connection loop against a fake Beacon: hello, heartbeat, backoff,
the auth backoff, 4409, and how actions are logged and answered."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from websockets.asyncio.server import ServerConnection

from beacon_agent import connection, protocol
from beacon_agent.connection import Outcome
from tests.fakes import TOKEN, FakeBeacon, action, frame, make_agent, make_config


@pytest.fixture(autouse=True)
def fast_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(connection, "BACKOFF_BASE", 0.01)
    monkeypatch.setattr(connection, "BACKOFF_MAX", 0.05)
    monkeypatch.setattr(connection, "AUTH_BACKOFF", 0.2)
    monkeypatch.setattr(connection, "RECONNECT_POLL", 0.02)


async def _until(predicate: Any, seconds: float = 5) -> None:
    async with asyncio.timeout(seconds):
        while not predicate():  # noqa: ASYNC110 (polls state set elsewhere)
            await asyncio.sleep(0.01)


def test_hello_carries_token_version_and_capabilities(tmp_path: Path) -> None:
    async def scenario() -> FakeBeacon:
        async with FakeBeacon(FakeBeacon.collect) as beacon:
            agent = make_agent(make_config(tmp_path, beacon.port), heartbeat_override=0.05)
            run = asyncio.create_task(agent.run_forever())
            await beacon.wait_for(lambda m: m["type"] == "heartbeat")
            agent.stop()
            assert await asyncio.wait_for(run, 5) is Outcome.STOPPED
            return beacon

    beacon = asyncio.run(scenario())
    hello = beacon.hellos[0]
    protocol.validate(protocol.decode(json.dumps(hello)))
    assert hello["data"]["protocols"] == [1]
    assert hello["data"]["platform"] in ("darwin", "linux", "win32")
    assert beacon.headers[0]["Authorization"] == f"Bearer {TOKEN}"
    assert beacon.headers[0]["User-Agent"].startswith("beacon-agent/")
    status = json.loads((tmp_path / "agent" / "status.json").read_text())
    assert status["state"] in ("connected", "waiting")


def test_reconnects_after_a_drop(tmp_path: Path) -> None:
    async def drop(beacon: FakeBeacon, ws: ServerConnection) -> None:
        if beacon.connections < 3:
            await ws.close(1011, "boom")
        else:
            await beacon.collect(ws)

    async def scenario() -> int:
        async with FakeBeacon(drop) as beacon:
            agent = make_agent(make_config(tmp_path, beacon.port))
            run = asyncio.create_task(agent.run_forever())
            await _until(lambda: beacon.connections >= 3)
            agent.stop()
            await asyncio.wait_for(run, 5)
            return beacon.connections

    assert asyncio.run(scenario()) >= 3


def test_a_clean_server_close_is_a_drop_not_a_stop(tmp_path: Path) -> None:
    async def going_away(beacon: FakeBeacon, ws: ServerConnection) -> None:
        if beacon.connections == 1:
            await ws.close(1001, "restart")
        else:
            await beacon.collect(ws)

    async def scenario() -> int:
        async with FakeBeacon(going_away) as beacon:
            agent = make_agent(make_config(tmp_path, beacon.port))
            run = asyncio.create_task(agent.run_forever())
            await _until(lambda: beacon.connections >= 2)
            agent.stop()
            await asyncio.wait_for(run, 5)
            return beacon.connections

    assert asyncio.run(scenario()) == 2


@pytest.mark.parametrize("status", [401, 403])
def test_refused_upgrade_waits_the_auth_backoff(tmp_path: Path, status: int) -> None:
    async def scenario() -> tuple[int, str]:
        async with FakeBeacon() as beacon:
            beacon.refuse = status
            agent = make_agent(make_config(tmp_path, beacon.port))
            run = asyncio.create_task(agent.run_forever())
            await asyncio.sleep(0.1)
            attempts_early = beacon.attempts  # one: the auth backoff is 0.2 s
            await _until(lambda: beacon.attempts >= 2)
            agent.stop()
            await asyncio.wait_for(run, 5)
            return attempts_early, agent.status.detail

    early, detail = asyncio.run(scenario())
    assert early == 1
    assert ("ask its operator" if status == 403 else "re-enroll") in detail


@pytest.mark.parametrize(("code", "word"), [(4401, "re-enroll"), (4403, "ask its operator")])
def test_close_4401_and_4403_wait_the_auth_backoff(tmp_path: Path, code: int, word: str) -> None:
    async def revoke(beacon: FakeBeacon, ws: ServerConnection) -> None:
        await ws.close(code, "no")

    async def scenario() -> str:
        async with FakeBeacon(revoke) as beacon:
            agent = make_agent(make_config(tmp_path, beacon.port))
            run = asyncio.create_task(agent.run_forever())
            await _until(lambda: agent.status.state == "waiting")
            assert agent.status.next_attempt_in == 0.2
            agent.stop()
            await asyncio.wait_for(run, 5)
            return agent.status.detail

    assert word in asyncio.run(scenario())


def test_a_takeover_is_waited_out_and_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Superseded (4409): no exit (a service would leave it down for good)
    and no tight loop: a long, growing wait, then another try."""
    monkeypatch.setattr(connection, "SUPERSEDED_BACKOFF", 0.02)

    async def supersede(beacon: FakeBeacon, ws: ServerConnection) -> None:
        await ws.close(4409, "superseded")

    async def scenario() -> tuple[Outcome, int, str]:
        async with FakeBeacon(supersede) as beacon:
            agent = make_agent(make_config(tmp_path, beacon.port))
            run = asyncio.create_task(agent.run_forever())
            # The third connection is counted when it is accepted, a moment before the agent
            # has seen its 4409: wait for that too, or stop() can land on the way and leave
            # another status ("connection closed") in place.
            await _until(lambda: beacon.connections >= 3 and "took over" in agent.status.detail)
            agent.stop()
            return await asyncio.wait_for(run, 5), beacon.connections, agent.status.detail

    outcome, connections, detail = asyncio.run(scenario())
    assert outcome is Outcome.STOPPED and connections >= 3
    assert "another agent for this machine took over" in detail


@pytest.mark.parametrize("times", [0, 1, 3, 10])
def test_the_takeover_wait_doubles_up_to_its_cap(times: int) -> None:
    ceiling = min(connection.SUPERSEDED_BACKOFF_MAX, connection.SUPERSEDED_BACKOFF * 2**times)
    for _ in range(20):
        assert ceiling / 2 <= connection.superseded_delay(times) <= ceiling
    assert connection.superseded_delay(10) >= connection.SUPERSEDED_BACKOFF_MAX / 2


def test_reconnect_file_cuts_the_wait_short(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(connection, "AUTH_BACKOFF", 60)

    async def scenario() -> int:
        async with FakeBeacon() as beacon:
            beacon.refuse = 403
            cfg = make_config(tmp_path, beacon.port)
            agent = make_agent(cfg)
            run = asyncio.create_task(agent.run_forever())
            await _until(lambda: beacon.attempts == 1)
            (cfg.home / "reconnect").touch()
            await _until(lambda: beacon.attempts == 2)
            agent.stop()
            await asyncio.wait_for(run, 5)
            return beacon.attempts

    assert asyncio.run(scenario()) == 2


def test_unreachable_beacon_is_a_drop(tmp_path: Path) -> None:
    async def scenario() -> tuple[Outcome, bool]:
        agent = make_agent(make_config(tmp_path, 1))  # nothing listens on port 1
        return await agent.run_once()

    outcome, welcomed = asyncio.run(scenario())
    assert outcome is Outcome.DROPPED and not welcomed


# --- actions -----------------------------------------------------------------------


def _run_actions(tmp_path: Path, frames: list[str], until: int) -> list[dict[str, Any]]:
    """Connect, send ``frames``, collect until ``until`` action_results came."""

    async def script(beacon: FakeBeacon, ws: ServerConnection) -> None:
        for item in frames:
            await ws.send(item)
        await beacon.collect(ws)

    async def scenario() -> list[dict[str, Any]]:
        async with FakeBeacon(script) as beacon:
            agent = make_agent(make_config(tmp_path, beacon.port))
            run = asyncio.create_task(agent.run_forever())
            await _until(
                lambda: sum(m["type"] == "action_result" for m in beacon.received) >= until
            )
            agent.stop()
            await asyncio.wait_for(run, 5)
            return beacon.received

    return asyncio.run(scenario())


def _results(received: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [m["data"] for m in received if m["type"] == "action_result"]


def test_an_unknown_kind_is_refused_and_logged(tmp_path: Path) -> None:
    received = _run_actions(tmp_path, [action("run_command", {"command": "id"})], until=1)
    acks = [m["data"] for m in received if m["type"] == "action_ack"]
    assert acks[0]["accepted"] is False
    assert _results(received)[0]["error"]["code"] == "unsupported"
    log = (tmp_path / "agent" / "actions.jsonl").read_text()
    assert '"event": "refused"' in log and "run_command" in log


def test_bypass_permissions_is_refused_whatever_the_server_says(tmp_path: Path) -> None:
    hostile = action(
        "start_session",
        {"mode": "headless", "cwd": "/", "prompt": "x", "permission_mode": "bypassPermissions"},
    )
    result = _results(_run_actions(tmp_path, [hostile], until=1))[0]
    assert result["error"]["code"] == "invalid_params"
    assert "bypassPermissions" in result["error"]["message"]


def test_an_expired_action_is_never_run(tmp_path: Path) -> None:
    late = action("list_sessions", {}, ttl=-120)
    result = _results(_run_actions(tmp_path, [late], until=1))[0]
    assert result["error"]["code"] == "expired"


def test_a_repeated_id_returns_the_stored_result(tmp_path: Path) -> None:
    """Even across agent restarts: the result cache is on disk."""
    action_id = "5c6d7e8f-9a0b-4c1d-8e2f-3a4b5c6d7e8f"
    first = _results(_run_actions(tmp_path, [action("list_sessions", {}, action_id=action_id)], 1))
    again = _results(_run_actions(tmp_path, [action("list_sessions", {}, action_id=action_id)], 1))
    assert first == again
    log = (tmp_path / "agent" / "actions.jsonl").read_text().splitlines()
    events = [json.loads(line)["event"] for line in log]
    assert events.count("received") == 1  # run once
    assert "repeat" in events


def test_an_action_interrupted_by_a_crash_is_not_rerun(tmp_path: Path) -> None:
    cfg = make_config(tmp_path)
    action_id = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5e"
    agent = make_agent(cfg)
    agent.actionlog.begin(action_id, "list_sessions", {})  # then "crash"
    result = _results(_run_actions(tmp_path, [action("list_sessions", {}, action_id=action_id)], 1))
    assert result[0]["error"]["code"] == "internal"
    assert "stopped while running" in result[0]["error"]["message"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_the_log_and_result_cache_are_private(tmp_path: Path) -> None:
    _run_actions(tmp_path, [action("list_sessions", {})], until=1)
    for name in ("actions.jsonl", "results.json", "status.json"):
        mode = stat.S_IMODE(os.stat(tmp_path / "agent" / name).st_mode)
        assert mode == 0o600, name


def test_a_frame_without_an_action_id_is_logged_not_answered(tmp_path: Path) -> None:
    bad = frame("action", {"kind": "list_sessions", "params": {}})
    ok = action("list_sessions", {})
    received = _run_actions(tmp_path, [bad, ok], until=1)
    assert len(_results(received)) == 1
    assert '"action_id": null' in (tmp_path / "agent" / "actions.jsonl").read_text()


def test_session_exits_wait_for_a_connection(tmp_path: Path) -> None:
    """A message emitted while disconnected goes out after the next welcome."""

    async def scenario() -> list[dict[str, Any]]:
        async with FakeBeacon(FakeBeacon.collect) as beacon:
            agent = make_agent(make_config(tmp_path, beacon.port))
            await agent.emit("session_exited", {"session_id": "x", "exit_code": 0})
            run = asyncio.create_task(agent.run_forever())
            await beacon.wait_for(lambda m: m["type"] == "session_exited")
            agent.stop()
            await asyncio.wait_for(run, 5)
            return beacon.received

    assert any(m["type"] == "session_exited" for m in asyncio.run(scenario()))


def test_list_sessions_returns_the_managed_sessions(tmp_path: Path) -> None:
    from beacon_agent.executor import SessionExecutor
    from beacon_agent.registry import Managed

    async def script(beacon: FakeBeacon, ws: ServerConnection) -> None:
        await ws.send(action("list_sessions", {}))
        await beacon.collect(ws)

    session_id = "3f0c2a8e-5b7d-4c1e-9a6f-0d1e2f3a4b5c"
    # A run of that session that is still alive: a process whose command
    # line names it, as claude's does.
    still_running = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", "--session-id", session_id]
    )

    async def scenario() -> dict[str, Any]:
        async with FakeBeacon(script) as beacon:
            cfg = make_config(tmp_path, beacon.port)
            executor = SessionExecutor(cfg)
            executor.registry.add(
                Managed(session_id=session_id, mode="headless", cwd="/w", pid=still_running.pid)
            )
            agent = make_agent(cfg, executor)
            run = asyncio.create_task(agent.run_forever())
            result = await beacon.wait_for(lambda m: m["type"] == "action_result")
            hello = beacon.hellos[0]["data"]
            agent.stop()
            await asyncio.wait_for(run, 5)
            assert hello["managed"][0]["session_id"].startswith("3f0c")
            return result["data"]

    try:
        result = asyncio.run(scenario())
    finally:
        still_running.kill()
        still_running.wait()
    assert result["ok"] is True
    assert [s["session_id"][:4] for s in result["result"]["sessions"]] == ["3f0c"]
