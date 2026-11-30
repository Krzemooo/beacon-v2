"""Headless sessions with a fake claude: start, resume, stop, and every
refusal the agent makes on its own (PLAN-009 acceptance 4, 6, 7, 8)."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import uuid
from collections.abc import Awaitable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar

import pytest

from beacon_agent import procs, protocol
from beacon_agent.actions.headless import outcome
from beacon_agent.executor import SessionExecutor
from beacon_agent.registry import Managed
from tests.fakes import make_config

T = TypeVar("T")


def run(coro: Awaitable[T]) -> T:
    return asyncio.run(coro)  # type: ignore[arg-type]


def act(kind: str, **params: Any) -> protocol.Action:
    return protocol.parse_action(
        {
            "action_id": str(uuid.uuid4()),
            "kind": kind,
            "expires_at": (datetime.now(UTC) + timedelta(seconds=60)).isoformat(),
            "params": params,
        }
    )


class Harness:
    def __init__(self, tmp_path: Path, claude: Path | None, **config: Any) -> None:
        self.root = tmp_path / "src"
        self.root.mkdir(exist_ok=True)
        values: dict[str, Any] = {
            "allowed_roots": [str(self.root)],
            "max_concurrent": 2,
            "allowed_tools": ["Read", "Edit", "Bash(npm test *)"],
        }
        if claude is not None:
            values["claude_path"] = str(claude)
        values.update(config)
        self.config = make_config(tmp_path, **values)
        self.executor = SessionExecutor(self.config)
        self.emitted: list[tuple[str, dict[str, Any]]] = []
        self.exited = asyncio.Event()

        async def emit(kind: str, data: dict[str, Any]) -> None:
            self.emitted.append((kind, data))
            if kind == "session_exited":
                self.exited.set()

        self.executor.emit = emit
        self.log = tmp_path / "claude.log"

    async def __aenter__(self) -> Harness:
        await self.executor.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        # Kill what is still running and reap it, so no process outlives
        # the test (and asyncio does not complain about it later).
        for managed in self.executor.registry.running():
            if managed.pid:
                procs.kill(managed.pid)
        for proc in list(self.executor.headless.procs.values()):
            await proc.wait()
        await self.executor.close()

    async def do(self, kind: str, **params: Any) -> dict[str, Any]:
        return await self.executor.run(act(kind, **params))

    async def wait_exit(self, count: int = 1, seconds: float = 10) -> list[dict[str, Any]]:
        async with asyncio.timeout(seconds):
            while sum(k == "session_exited" for k, _ in self.emitted) < count:
                self.exited.clear()
                await self.exited.wait()
        return [d for k, d in self.emitted if k == "session_exited"]

    def calls(self) -> list[dict[str, Any]]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]


def ok(result: dict[str, Any]) -> dict[str, Any]:
    assert result["ok"] is True, result
    data: dict[str, Any] = result["result"]
    return data


def error(result: dict[str, Any]) -> str:
    assert result["ok"] is False, result
    code: str = result["error"]["code"]
    return code


def test_capabilities_come_from_claude(tmp_path: Path, fake_claude: Path) -> None:
    async def scenario() -> dict[str, Any]:
        async with Harness(tmp_path, fake_claude) as h:
            return h.executor.capabilities()

    caps = run(scenario())
    assert caps["headless"] and caps["resume"] and caps["permission_prompts"]
    assert caps["claude"] == "2.1.330"


def test_start_runs_claude_with_its_own_session_id(tmp_path: Path, fake_claude: Path) -> None:
    async def scenario() -> tuple[dict[str, Any], list[dict[str, Any]], Harness]:
        async with Harness(tmp_path, fake_claude) as h:
            result = ok(
                await h.do(
                    "start_session",
                    mode="headless",
                    cwd=str(h.root),
                    prompt="Run the tests",
                    permission_mode="acceptEdits",
                    allowed_tools=["Read", "Bash(npm test *)"],
                )
            )
            exits = await h.wait_exit()
            return result, exits, h

    result, exits, h = run(scenario())
    session_id = result["session_id"]
    assert str(uuid.UUID(session_id)) == session_id and result["mode"] == "headless"
    call = h.calls()[0]
    argv = call["argv"]
    assert argv[:3] == ["-p", "--session-id", session_id]
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"
    assert argv[argv.index("--permission-prompts") + 1] == "none"
    assert argv[-3:] == ["--allowedTools", "Read", "Bash(npm test *)"]
    assert "--bare" not in argv
    assert call["prompt"] == "Run the tests"  # on stdin ...
    assert not any("Run the tests" in arg for arg in argv)  # ... never in argv
    assert Path(call["cwd"]).resolve() == h.root.resolve()
    assert exits == [
        {
            "session_id": session_id,
            "exit_code": 0,
            "result_text": "echo: Run the tests",
            "cost_usd": 0.01,
            "is_error": False,
        }
    ]
    run_file = h.config.runs_dir / f"{session_id}.jsonl"
    assert '"type": "result"' in run_file.read_text()
    if sys.platform != "win32":
        assert stat.S_IMODE(run_file.stat().st_mode) == 0o600
        assert stat.S_IMODE(h.config.runs_dir.stat().st_mode) == 0o700
    listed = h.executor.registry.get(session_id)
    assert listed is not None and listed.state == "exited"


def _symlink_or_skip(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("cannot create symlinks here")


def test_cwd_must_resolve_under_an_allowed_root(tmp_path: Path, fake_claude: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()

    async def scenario() -> list[str]:
        async with Harness(tmp_path, fake_claude) as h:
            _symlink_or_skip(h.root / "escape", outside)
            (h.root / "inner").mkdir()
            codes = []
            for cwd in [
                str(outside),
                str(h.root / "escape"),  # a symlink inside the root, pointing out
                str(h.root / "inner" / ".." / ".." / "outside"),
                str(h.root / "missing"),
                "/",
            ]:
                codes.append(
                    error(await h.do("start_session", mode="headless", cwd=cwd, prompt="x"))
                )
            ok(await h.do("start_session", mode="headless", cwd=str(h.root / "inner"), prompt="x"))
            await h.wait_exit()
            return codes

    assert run(scenario()) == ["cwd_not_allowed"] * 5


def test_no_allowed_roots_means_nothing_starts(tmp_path: Path, fake_claude: Path) -> None:
    async def scenario() -> dict[str, Any]:
        async with Harness(tmp_path, fake_claude, allowed_roots=[]) as h:
            return await h.do("start_session", mode="headless", cwd=str(h.root), prompt="x")

    result = run(scenario())
    assert error(result) == "cwd_not_allowed" and "no allowed_roots" in result["error"]["message"]


def test_max_concurrent(tmp_path: Path, fake_claude: Path) -> None:
    async def scenario() -> str:
        async with Harness(tmp_path, fake_claude, max_concurrent=2) as h:
            for _ in range(2):
                ok(await h.do("start_session", mode="headless", cwd=str(h.root), prompt="SLEEP 30"))
            third = await h.do("start_session", mode="headless", cwd=str(h.root), prompt="x")
            return error(third)

    assert run(scenario()) == "limit_reached"


def test_starts_arriving_together_stay_within_max_concurrent(
    tmp_path: Path, fake_claude: Path
) -> None:
    async def scenario() -> list[dict[str, Any]]:
        async with Harness(tmp_path, fake_claude, max_concurrent=1) as h:
            start = {"mode": "headless", "cwd": str(h.root), "prompt": "SLEEP 30"}
            return list(
                await asyncio.gather(h.do("start_session", **start), h.do("start_session", **start))
            )

    results = run(scenario())
    assert sorted(r["ok"] for r in results) == [False, True]
    assert [r["error"]["code"] for r in results if not r["ok"]] == ["limit_reached"]


def test_two_inputs_arriving_together_resume_the_session_once(
    tmp_path: Path, fake_claude: Path
) -> None:
    async def scenario() -> tuple[list[dict[str, Any]], int]:
        async with Harness(tmp_path, fake_claude) as h:
            started = ok(await h.do("start_session", mode="headless", cwd=str(h.root), prompt="go"))
            await h.wait_exit()
            sid = started["session_id"]
            results = await asyncio.gather(
                h.do("send_input", session_id=sid, text="SLEEP 30"),
                h.do("send_input", session_id=sid, text="SLEEP 30"),
            )
            return list(results), len(h.executor.headless.procs)

    results, running = run(scenario())
    assert sorted(r["ok"] for r in results) == [False, True]
    assert [r["error"]["code"] for r in results if not r["ok"]] == ["busy"]
    assert running == 1  # one claude --resume, not two


def test_send_input_resumes_a_finished_session_and_is_busy_while_running(
    tmp_path: Path, fake_claude: Path
) -> None:
    async def scenario() -> tuple[str, str, dict[str, Any], list[dict[str, Any]], Harness]:
        async with Harness(tmp_path, fake_claude) as h:
            started = ok(
                await h.do("start_session", mode="headless", cwd=str(h.root), prompt="SLEEP 1")
            )
            sid = started["session_id"]
            busy = error(await h.do("send_input", session_id=sid, text="more"))
            await h.wait_exit()
            no_submit = error(await h.do("send_input", session_id=sid, text="x", submit=False))
            resumed = ok(await h.do("send_input", session_id=sid, text="Now the lint"))
            exits = await h.wait_exit(2)
            return busy, no_submit, resumed, exits, h

    busy, no_submit, resumed, exits, h = run(scenario())
    assert busy == "busy" and no_submit == "invalid_params"
    assert resumed["resumed"] is True
    second = h.calls()[1]
    assert second["argv"][:3] == ["-p", "--resume", resumed["session_id"]]
    assert second["prompt"] == "Now the lint"
    assert exits[1]["result_text"] == "echo: Now the lint"
    managed = h.executor.registry.get(resumed["session_id"])
    assert managed is not None and managed.runs == 2


def test_stop_interrupts_then_terminates(
    tmp_path: Path, fake_claude: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(ignore_int: bool) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        if ignore_int:
            monkeypatch.setenv("FAKE_CLAUDE_IGNORE_INT", "1")
        async with Harness(tmp_path / str(ignore_int), fake_claude) as h:
            started = ok(
                await h.do("start_session", mode="headless", cwd=str(h.root), prompt="SLEEP 60")
            )
            # Its handlers are installed before it writes "init".
            run_file = h.executor.headless.run_file(started["session_id"])
            async with asyncio.timeout(10):
                while '"init"' not in run_file.read_text():  # noqa: ASYNC110
                    await asyncio.sleep(0.02)
            stopped = ok(await h.do("stop_session", session_id=started["session_id"], grace_s=1))
            exits = await h.wait_exit()
            again = ok(await h.do("stop_session", session_id=started["session_id"], grace_s=1))
            assert again["already_exited"] is True
            return stopped, exits

    for path in (tmp_path / "False", tmp_path / "True"):
        path.mkdir()
    stopped, exits = run(scenario(False))
    assert stopped["exit_code"] == (130 if sys.platform != "win32" else stopped["exit_code"])
    assert exits[0]["result_text"] == "interrupted"
    stopped, exits = run(scenario(True))
    if sys.platform != "win32":
        assert stopped["exit_code"] == 143  # SIGTERM, Claude Code's SessionEnd path


def test_unknown_sessions_are_not_managed(tmp_path: Path, fake_claude: Path) -> None:
    async def scenario() -> list[str]:
        async with Harness(tmp_path, fake_claude) as h:
            other = str(uuid.uuid4())
            return [
                error(await h.do("send_input", session_id=other, text="hi")),
                error(await h.do("stop_session", session_id=other)),
            ]

    assert run(scenario()) == ["not_managed", "not_managed"]


def test_without_claude_nothing_starts(tmp_path: Path) -> None:
    async def scenario() -> tuple[dict[str, Any], dict[str, Any]]:
        async with Harness(tmp_path, None) as h:
            result = await h.do("start_session", mode="headless", cwd=str(h.root), prompt="x")
            return result, h.executor.capabilities()

    result, caps = run(scenario())
    assert error(result) == "unsupported" and not caps["headless"]
    assert "claude_path is not configured" in result["error"]["message"]


def test_a_claude_without_session_id_loses_the_capability(
    tmp_path: Path, fake_claude: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_OLD", "1")

    async def scenario() -> tuple[dict[str, Any], str | None]:
        async with Harness(tmp_path, fake_claude) as h:
            return h.executor.capabilities(), h.executor.claude_problem

    caps, problem = run(scenario())
    assert not caps["headless"] and problem is not None and "--session-id" in problem


def test_runs_that_ended_while_the_agent_was_down_are_reported(
    tmp_path: Path, fake_claude: Path
) -> None:
    async def scenario() -> list[dict[str, Any]]:
        h = Harness(tmp_path, fake_claude)
        sid = str(uuid.uuid4())
        h.config.runs_dir.mkdir(parents=True)
        (h.config.runs_dir / f"{sid}.jsonl").write_text(
            json.dumps({"type": "result", "result": "done earlier", "is_error": False}) + "\n"
        )
        # A pid that is surely not running.
        h.executor.registry.add(
            Managed(session_id=sid, mode="headless", cwd=str(h.root), pid=2**22 + 12345)
        )
        async with h:
            return await h.wait_exit()

    exits = run(scenario())
    assert exits[0]["result_text"] == "done earlier" and exits[0]["exit_code"] is None


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no ps; the pid check alone")
def test_a_reused_pid_is_not_taken_for_an_earlier_run(tmp_path: Path, fake_claude: Path) -> None:
    """After a reboot the pid in state.json can be some other process: it is
    reported as ended, never watched (or later signalled) as the run."""

    async def scenario() -> list[dict[str, Any]]:
        h = Harness(tmp_path, fake_claude)
        sid = str(uuid.uuid4())
        # This test's own process: alive, and certainly not that run.
        h.executor.registry.add(
            Managed(session_id=sid, mode="headless", cwd=str(h.root), pid=os.getpid())
        )
        async with h:
            return await h.wait_exit()

    exits = run(scenario())
    assert exits[0]["exit_code"] is None


def test_the_reported_outcome_carries_no_control_characters(tmp_path: Path) -> None:
    run_file = tmp_path / "run.jsonl"
    line = {"type": "result", "result": "done\x00\x1b[2J ok\n", "total_cost_usd": float("nan")}
    run_file.write_text(json.dumps(line) + "\n")

    assert outcome(run_file) == {"result_text": "done[2J ok\n"}


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX executable bit")
def test_a_non_executable_claude_is_refused(tmp_path: Path) -> None:
    script = tmp_path / "claude"
    script.write_text("#!/bin/sh\n")
    os.chmod(script, 0o644)

    async def scenario() -> dict[str, Any]:
        async with Harness(tmp_path, script) as h:
            return await h.do("start_session", mode="headless", cwd=str(h.root), prompt="x")

    assert "not executable" in run(scenario())["error"]["message"]


@pytest.mark.parametrize(
    ("machine_list", "asked"),
    [
        ([], ["Read"]),
        (["Read"], ["Bash"]),
        (["Bash(npm test *)"], ["Bash(*)"]),
        (["Read"], ["Read", "Bash(npm test *)"]),
    ],
    ids=["none-listed", "bare-bash", "wider-pattern", "one-of-two"],
)
def test_tool_rules_must_be_on_the_machines_own_list(
    tmp_path: Path, fake_claude: Path, machine_list: list[str], asked: list[str]
) -> None:
    async def scenario() -> tuple[dict[str, Any], Harness]:
        async with Harness(tmp_path, fake_claude, allowed_tools=machine_list) as h:
            result = await h.do(
                "start_session", mode="headless", cwd=str(h.root), prompt="x", allowed_tools=asked
            )
            return result, h

    result, h = run(scenario())
    assert error(result) == "invalid_params"
    assert h.calls() == []  # claude was never started


def test_a_start_without_tool_rules_needs_no_list(tmp_path: Path, fake_claude: Path) -> None:
    async def scenario() -> dict[str, Any]:
        async with Harness(tmp_path, fake_claude, allowed_tools=[]) as h:
            result = await h.do("start_session", mode="headless", cwd=str(h.root), prompt="x")
            await h.wait_exit()
            return result

    assert ok(run(scenario()))["mode"] == "headless"


@pytest.mark.parametrize(
    "cwd",
    ["\\\\server\\share\\src", "\\\\?\\C:\\src", "//server/share/src", "/elsewhere/src"],
    ids=["unc", "device", "unc-slashes", "outside"],
)
def test_a_refused_cwd_is_never_looked_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cwd: str
) -> None:
    from beacon_agent.actions import guards
    from beacon_agent.actions.base import ActionFailed

    root = tmp_path / "src"
    root.mkdir()
    looked_up: list[str] = []
    real_resolve = Path.resolve

    def recording_resolve(self: Path, strict: bool = False) -> Path:
        looked_up.append(str(self))
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", recording_resolve)

    with pytest.raises(ActionFailed) as refused:
        guards.allowed_cwd(cwd, (root,))

    assert refused.value.code == "cwd_not_allowed"
    assert set(looked_up) <= {str(root)}  # at most the configured root, never the path asked
