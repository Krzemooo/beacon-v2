"""Shared fixtures: a fake ``claude`` executable and a temp agent home.

No test ever runs the real Claude Code or touches the real ~/.beacon or
~/.claude: HOME and BEACON_AGENT_HOME point into the test's temp dir.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

FAKE = Path(__file__).resolve().parent / "fake_claude.py"


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("BEACON_AGENT_HOME", str(home / ".beacon" / "agent"))
    return home


@pytest.fixture
def fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An executable ``claude`` that runs tests/fake_claude.py.

    POSIX: a script with this interpreter in its shebang. Windows: the
    agent requires a native ``claude.exe``, so CI freezes the fake with
    PyInstaller and names it in BEACON_TEST_CLAUDE_EXE; without it the
    tests that need to run claude are skipped.
    """
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(tmp_path / "claude.log"))
    if sys.platform == "win32":
        exe = os.environ.get("BEACON_TEST_CLAUDE_EXE")
        if not exe:
            pytest.skip("set BEACON_TEST_CLAUDE_EXE to a frozen fake claude.exe")
        return Path(exe)
    path = tmp_path / "bin" / "claude"
    path.parent.mkdir(exist_ok=True)
    path.write_text(
        f"#!{sys.executable}\nimport runpy\nrunpy.run_path({str(FAKE)!r}, run_name='__main__')\n"
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path
