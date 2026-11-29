"""Interactive sessions in a real tmux, on a private server per test
(``tmux -L <unique>``, killed afterwards) and with the fake claude. Never
the user's own tmux server (PLAN-009 acceptance 5, 6, 7)."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from beacon_agent.actions import tmux as tmux_module
from tests.test_headless import Harness, error, ok, run

TMUX = shutil.which("tmux")
pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or TMUX is None, reason="interactive sessions need tmux"
)


@pytest.fixture
def socket_name(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """A private tmux server: its own socket name, in its own short temp
    directory (socket paths are limited to ~100 bytes), removed after."""
    monkeypatch.setattr(tmux_module, "WATCH_EVERY_S", 0.2)
    socket_dir = tempfile.mkdtemp(prefix="bt-", dir="/tmp")
    monkeypatch.setenv("TMUX_TMPDIR", socket_dir)
    monkeypatch.delenv("TMUX", raising=False)
    name = f"beacon-test-{uuid.uuid4().hex[:8]}"
    yield name
    assert TMUX is not None
    subprocess.run([TMUX, "-L", name, "kill-server"], capture_output=True, timeout=10)
    shutil.rmtree(socket_dir, ignore_errors=True)


def harness(tmp_path: Path, claude: Path, socket_name: str, **extra: Any) -> Harness:
    assert TMUX is not None
    return Harness(
        tmp_path, claude, tmux_path=TMUX, tmux_socket=socket_name, interactive_ready_s=5, **extra
    )


async def _typed(h: Harness, count: int, seconds: float = 5) -> list[str]:
    async with asyncio.timeout(seconds):
        while True:
            typed = [c["typed"] for c in h.calls() if "typed" in c]
            if len(typed) >= count:
                return typed
            await asyncio.sleep(0.05)


def _sessions(socket_name: str) -> list[str]:
    assert TMUX is not None
    done = subprocess.run(
        [TMUX, "-L", socket_name, "list-sessions", "-F", "#{session_name}"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    return done.stdout.split()


def test_interactive_capability_needs_tmux(
    tmp_path: Path, fake_claude: Path, socket_name: str
) -> None:
    async def scenario() -> tuple[dict[str, Any], dict[str, Any]]:
        async with harness(tmp_path / "a", fake_claude, socket_name) as h:
            with_tmux = h.executor.capabilities()
        async with Harness(tmp_path / "b", fake_claude) as h:
            without = h.executor.capabilities()
            refused = await h.do("start_session", mode="interactive", cwd=str(h.root))
            assert error(refused) == "unsupported"
        return with_tmux, without

    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    with_tmux, without = run(scenario())
    assert with_tmux["interactive"] is True and with_tmux["tmux"]
    assert without["interactive"] is False


def test_start_types_the_prompt_and_send_pastes_more(
    tmp_path: Path, fake_claude: Path, socket_name: str
) -> None:
    async def scenario() -> tuple[dict[str, Any], list[str], Harness, list[str]]:
        async with harness(tmp_path, fake_claude, socket_name) as h:
            started = ok(
                await h.do(
                    "start_session",
                    mode="interactive",
                    cwd=str(h.root),
                    prompt="Look at the failing build",
                )
            )
            names = _sessions(socket_name)
            await _typed(h, 1)
            ok(await h.do("send_input", session_id=started["session_id"], text="and the lint"))
            typed = await _typed(h, 2)
            return started, typed, h, names

    started, typed, h, names = run(scenario())
    assert started["tmux_session"] == "beacon-" + started["session_id"][:8]
    assert names == [started["tmux_session"]]
    launch = next(c for c in h.calls() if c.get("interactive"))
    assert launch["argv"][:2] == ["--session-id", started["session_id"]]
    assert "-p" not in launch["argv"]
    assert typed == ["Look at the failing build", "and the lint"]


def test_stop_sends_exit_and_reports_the_end(
    tmp_path: Path, fake_claude: Path, socket_name: str
) -> None:
    async def scenario() -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
        async with harness(tmp_path, fake_claude, socket_name) as h:
            started = ok(await h.do("start_session", mode="interactive", cwd=str(h.root)))
            await asyncio.sleep(0.5)
            stopped = ok(await h.do("stop_session", session_id=started["session_id"], grace_s=5))
            exits = await h.wait_exit()
            return stopped, exits, [c["typed"] for c in h.calls() if "typed" in c]

    stopped, exits, typed = run(scenario())
    assert stopped["killed"] is False  # it left on /exit
    assert typed == ["/exit"]
    assert exits[0]["exit_code"] is None
    assert _sessions(socket_name) == []


def test_a_session_that_ends_on_its_own_is_reported(
    tmp_path: Path, fake_claude: Path, socket_name: str
) -> None:
    async def scenario() -> tuple[list[dict[str, Any]], str]:
        async with harness(tmp_path, fake_claude, socket_name) as h:
            started = ok(await h.do("start_session", mode="interactive", cwd=str(h.root)))
            sid = started["session_id"]
            await asyncio.sleep(0.5)
            ok(await h.do("send_input", session_id=sid, text="/exit"))
            exits = await h.wait_exit()
            after = error(await h.do("send_input", session_id=sid, text="hello?"))
            return exits, after

    exits, after = run(scenario())
    assert len(exits) == 1
    # The registry knows it ended; sending again is refused, nothing is typed.
    assert after in ("not_found", "busy", "unsupported", "not_managed", "internal")


def test_a_killed_tmux_session_is_not_found(
    tmp_path: Path, fake_claude: Path, socket_name: str
) -> None:
    async def scenario() -> str:
        async with harness(tmp_path, fake_claude, socket_name) as h:
            started = ok(await h.do("start_session", mode="interactive", cwd=str(h.root)))
            assert TMUX is not None
            subprocess.run(  # noqa: ASYNC221 (a quick, bounded test-side command)
                [TMUX, "-L", socket_name, "kill-session", "-t", started["tmux_session"]],
                capture_output=True,
                timeout=10,
            )
            return error(await h.do("send_input", session_id=started["session_id"], text="x"))

    assert run(scenario()) == "not_found"


def test_interactive_start_obeys_the_allowed_roots(
    tmp_path: Path, fake_claude: Path, socket_name: str
) -> None:
    async def scenario() -> str:
        async with harness(tmp_path, fake_claude, socket_name) as h:
            return error(await h.do("start_session", mode="interactive", cwd=str(tmp_path)))

    assert run(scenario()) == "cwd_not_allowed"
    assert _sessions(socket_name) == []


def test_a_directory_with_a_hash_in_its_name_is_taken_literally(
    tmp_path: Path, fake_claude: Path, socket_name: str
) -> None:
    """tmux expands formats in the start directory; the agent's cwd is a
    path, never a format."""

    async def scenario() -> tuple[Path, Harness]:
        async with harness(tmp_path, fake_claude, socket_name) as h:
            odd = h.root / "a#{session_name}b"
            odd.mkdir()
            ok(await h.do("start_session", mode="interactive", cwd=str(odd), prompt="hi"))
            await _typed(h, 1)
            return odd, h

    odd, h = run(scenario())
    launch = next(c for c in h.calls() if c.get("interactive"))
    assert Path(launch["cwd"]).resolve() == odd.resolve()
