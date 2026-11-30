"""Starting and stopping processes, per operating system.

Every process is started from an argv list with ``shell=False`` semantics
(``asyncio.create_subprocess_exec``): no shell parses anything, on any OS.
The prompt goes on stdin, never in argv: no quoting, no length limit, and
it does not show up in ``ps``.

A headless run must outlive the agent (a restart or an upgrade must not
kill a session that is working), so it gets its own process group and its
output goes straight to a file, not to a pipe the agent would have to
drain:

* POSIX: ``start_new_session=True`` (a new session and process group), so a
  signal to the agent's group never reaches it; stopping it signals its
  whole group.
* Windows: ``CREATE_NEW_PROCESS_GROUP`` (so ``CTRL_BREAK_EVENT`` can be sent
  to it) and ``CREATE_BREAKAWAY_FROM_JOB`` (so the Scheduled Task's job
  object, which is killed when the task restarts, does not take it along).
  If the job forbids breakaway, the spawn is retried without it and the
  agent reports ``orphan_on_restart`` in its hello.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import IO, Any

log = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"
# The Windows constants exist only on Windows; spelled out so this module
# imports (and is type-checked) everywhere.
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
CREATE_NO_WINDOW = 0x08000000
STILL_ACTIVE = 259
KILL_AFTER_TERM_S = 5.0


class SpawnError(Exception):
    pass


# Set when a Windows spawn had to fall back to staying in the job.
breakaway_refused = False


def creationflags(*, breakaway: bool) -> int:
    if not IS_WINDOWS:
        return 0
    flags = CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    return flags | CREATE_BREAKAWAY_FROM_JOB if breakaway else flags


async def spawn(
    argv: list[str], *, cwd: Path, stdin_text: str, stdout: IO[bytes], stderr: IO[bytes]
) -> asyncio.subprocess.Process:
    """Start ``argv`` detached from the agent, feed it ``stdin_text`` and
    close its stdin. Raises SpawnError."""
    global breakaway_refused
    kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "stdin": subprocess.PIPE,
        "stdout": stdout,
        "stderr": stderr,
    }
    if IS_WINDOWS:
        kwargs["creationflags"] = creationflags(breakaway=not breakaway_refused)
    else:
        kwargs["start_new_session"] = True
    try:
        proc = await asyncio.create_subprocess_exec(*argv, **kwargs)
    except PermissionError as exc:
        if not IS_WINDOWS or breakaway_refused:
            raise SpawnError(str(exc)) from exc
        # "Access denied": the job object does not allow breakaway.
        log.warning("cannot break away from the job object; runs end with the agent's task")
        breakaway_refused = True
        kwargs["creationflags"] = creationflags(breakaway=False)
        try:
            proc = await asyncio.create_subprocess_exec(*argv, **kwargs)
        except OSError as again:
            raise SpawnError(str(again)) from again
    except OSError as exc:
        raise SpawnError(str(exc)) from exc
    assert proc.stdin is not None
    try:
        proc.stdin.write(stdin_text.encode("utf-8"))
        await proc.stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        log.warning("the process closed its stdin before reading the prompt")
    finally:
        proc.stdin.close()
        with contextlib.suppress(Exception):
            await proc.stdin.wait_closed()
    return proc


def pid_alive(pid: int) -> bool:
    """Is a process with this id running? (For runs started by an earlier
    agent, which this one cannot ``wait()`` for.)"""
    if pid <= 0:
        return False
    if IS_WINDOWS:
        return _windows_pid_alive(pid)
    try:
        os.kill(pid, 0)  # signal 0: only checks that the process exists
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by someone else
    return True


async def is_run_of(pid: int, session_id: str) -> bool:
    """Is ``pid`` still the claude run of ``session_id``? After a reboot (or
    a long while) the pid an earlier agent wrote down can belong to an
    unrelated process, which must be neither waited for nor signalled; its
    command line (``--session-id``/``--resume <id>``) says whether it is
    ours. Windows has no ``ps``: the pid check alone."""
    if not pid_alive(pid):
        return False
    if IS_WINDOWS:
        return True
    ps = shutil.which("ps") or "/bin/ps"
    found = await run_capture([ps, "-ww", "-o", "command=", "-p", str(pid)])
    return found is not None and found[0] == 0 and session_id in found[1]


def _windows_pid_alive(pid: int) -> bool:
    # os.kill on Windows *terminates* for any signal but the two console
    # events, so it cannot be used as a probe; ask the kernel instead.
    import ctypes

    # A literal platform test, so mypy checks this body only on Windows.
    if sys.platform != "win32":
        raise RuntimeError("Windows only")
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def interrupt(pid: int) -> None:
    """The polite stop: SIGINT to the group (POSIX), CTRL_BREAK (Windows)."""
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        # Literal ``sys.platform`` tests (not IS_WINDOWS): mypy narrows on
        # these, so each OS type-checks only the calls it really has.
        if sys.platform == "win32":
            os.kill(pid, signal.CTRL_BREAK_EVENT)
        else:
            os.killpg(pid, signal.SIGINT)


def terminate(pid: int) -> None:
    """SIGTERM to the group (Claude Code runs its SessionEnd hook on it);
    TerminateProcess on Windows."""
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        if sys.platform == "win32":
            _windows_terminate(pid)
        else:
            os.killpg(pid, signal.SIGTERM)


def kill(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        if sys.platform == "win32":
            _windows_terminate(pid)
        else:
            os.killpg(pid, signal.SIGKILL)


def _windows_terminate(pid: int) -> None:
    import ctypes

    if sys.platform != "win32":
        raise RuntimeError("Windows only")
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
    if handle:
        try:
            kernel32.TerminateProcess(handle, 1)
        finally:
            kernel32.CloseHandle(handle)


async def wait_gone(pid: int, seconds: float, proc: asyncio.subprocess.Process | None) -> bool:
    """Wait up to ``seconds`` for the process to end; True if it did."""
    if proc is not None:
        try:
            await asyncio.wait_for(proc.wait(), seconds)
            return True
        except TimeoutError:
            return False
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while loop.time() < deadline:
        if not pid_alive(pid):
            return True
        await asyncio.sleep(0.1)
    return not pid_alive(pid)


async def stop(pid: int, grace_s: float, proc: asyncio.subprocess.Process | None = None) -> None:
    """Interrupt, then after ``grace_s`` terminate, then after 5 s more kill."""
    interrupt(pid)
    if await wait_gone(pid, grace_s, proc):
        return
    terminate(pid)
    if await wait_gone(pid, KILL_AFTER_TERM_S, proc):
        return
    kill(pid)
    await wait_gone(pid, 2.0, proc)


async def kill_and_reap(proc: asyncio.subprocess.Process) -> None:
    """End a short helper command that ran out of time, and wait for it, so
    no killed process is left behind unreaped."""
    with contextlib.suppress(ProcessLookupError):
        proc.kill()
    await proc.wait()


async def run_capture(argv: list[str], seconds: float = 5.0) -> tuple[int, str] | None:
    """Run a short command (``claude --version``, ``tmux -V``) and return
    (exit code, stdout+stderr), or None when it cannot run or times out.
    Bounded and never raising, like the reporter's ``tmux_capture``."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=creationflags(breakaway=False),
        )
    except OSError:
        return None
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), seconds)
    except TimeoutError:
        await kill_and_reap(proc)
        return None
    return proc.returncode or 0, out.decode("utf-8", "replace")
