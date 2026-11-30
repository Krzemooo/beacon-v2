"""Windows process handling (PLAN-009 step 8).

The rules are tested on every OS by switching ``IS_WINDOWS`` on and
faking the spawn; the real thing (a frozen fake ``claude.exe``) runs in
the windows-latest CI job through the ordinary headless tests.
"""

from __future__ import annotations

import asyncio
import io
import sys
from pathlib import Path
from typing import Any

import pytest

from beacon_agent import procs
from beacon_agent.actions import guards
from beacon_agent.actions.base import ActionFailed
from beacon_agent.executor import SessionExecutor
from tests.fakes import make_config


@pytest.mark.parametrize("name", ["claude.cmd", "claude.bat", "claude.CMD", "claude", "claude.ps1"])
def test_only_a_native_exe_is_accepted_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setattr(guards, "IS_WINDOWS", True)
    shim = tmp_path / name
    shim.write_text("@echo off\n")
    with pytest.raises(ActionFailed) as caught:
        guards.claude_executable(shim)
    assert caught.value.code == "claude_missing"
    assert "shims are refused" in caught.value.message


def test_a_native_exe_is_accepted_on_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(guards, "IS_WINDOWS", True)
    exe = tmp_path / "claude.exe"
    exe.write_bytes(b"MZ")
    assert guards.claude_executable(exe) == str(exe)


def test_creation_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(procs, "IS_WINDOWS", True)
    flags = procs.creationflags(breakaway=True)
    assert flags & procs.CREATE_NEW_PROCESS_GROUP
    assert flags & procs.CREATE_BREAKAWAY_FROM_JOB
    assert flags & procs.CREATE_NO_WINDOW
    assert not procs.creationflags(breakaway=False) & procs.CREATE_BREAKAWAY_FROM_JOB
    monkeypatch.setattr(procs, "IS_WINDOWS", False)
    assert procs.creationflags(breakaway=True) == 0


class FakeProcess:
    pid = 4242
    returncode = None

    def __init__(self) -> None:
        self.stdin = FakeStdin()


class FakeStdin:
    def __init__(self) -> None:
        self.data = b""

    def write(self, data: bytes) -> None:
        self.data += data

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        return None

    async def wait_closed(self) -> None:
        return None


def test_breakaway_refused_falls_back_and_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A job object that forbids breakaway: spawn again inside it, and say
    so (orphan_on_restart) so Beacon knows a task restart ends the runs."""
    monkeypatch.setattr(procs, "IS_WINDOWS", True)
    monkeypatch.setattr(procs, "breakaway_refused", False)
    calls: list[dict[str, Any]] = []

    async def fake_exec(*argv: str, **kwargs: Any) -> FakeProcess:
        calls.append(kwargs)
        if kwargs["creationflags"] & procs.CREATE_BREAKAWAY_FROM_JOB:
            raise PermissionError(5, "Access is denied")
        return FakeProcess()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    proc = asyncio.run(
        procs.spawn(
            ["claude.exe", "-p"],
            cwd=tmp_path,
            stdin_text="the prompt",
            stdout=io.BytesIO(),  # type: ignore[arg-type]
            stderr=io.BytesIO(),  # type: ignore[arg-type]
        )
    )
    assert len(calls) == 2 and "start_new_session" not in calls[0]
    assert not calls[1]["creationflags"] & procs.CREATE_BREAKAWAY_FROM_JOB
    assert proc.stdin.data == b"the prompt"  # type: ignore[attr-defined]
    assert procs.breakaway_refused is True
    executor = SessionExecutor(make_config(tmp_path))
    assert executor.orphan_on_restart() is True


def test_no_interactive_capability_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_claude: Path
) -> None:
    """Even with a tmux on the PATH: interactive sessions are not offered
    on Windows in v2.0 (PLAN-009 open question 1)."""
    monkeypatch.setattr(procs, "IS_WINDOWS", True)
    executor = SessionExecutor(
        make_config(tmp_path, claude_path=str(fake_claude), tmux_path=sys.executable)
    )
    monkeypatch.setattr(guards, "IS_WINDOWS", False)  # the fake is not an .exe on POSIX
    # The fake claude is spawned for real: POSIX rejects Windows creationflags.
    monkeypatch.setattr(procs, "creationflags", lambda *, breakaway: 0)
    asyncio.run(executor.detect())
    assert executor.capabilities()["interactive"] is False


@pytest.mark.skipif(sys.platform != "win32", reason="the real Windows kernel calls")
def test_pid_probe_on_windows() -> None:
    import os

    assert procs.pid_alive(os.getpid())
    assert not procs.pid_alive(2**22 + 12345)
