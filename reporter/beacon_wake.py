"""Wake an idle Claude Code session when an operator's reply from Beacon waits for it.

Beacon hands a reply out only on the answer to one of the session's hooks, and an idle session
runs none, so the reply would wait for whatever the user types next. Claude Code (2.1.224 and
later, macOS and Linux) gives every interactive session an inbox: a Unix socket whose path and
per-session token it exports to hooks as ``CLAUDE_CODE_MESSAGING_SOCKET`` and
``CLAUDE_CODE_MESSAGING_TOKEN``. A message posted there starts a new turn in an idle session,
and that turn runs the ``UserPromptSubmit`` hook, whose answer brings the reply the usual way.

Two halves, both driven by ``beacon_reporter.py`` (this module imports nothing of it):

* The hook side (``note_hook``, ``ensure_watcher``) runs inside every hook. It remembers, per
  session, the socket, the token, the Claude Code process and whether the session is idle, in a
  private file under ``~/.beacon/run``; when a session becomes idle it starts the watcher, detached,
  if none runs. It never waits, prints or raises into the hook.
* The watcher (``watch``) asks Beacon every few seconds, for idle sessions only, whether a reply
  waits (the reporter's ``waiting`` logic, passed in) and, if one does, posts ONE fixed message,
  ``WAKE_TEXT``, to that session's socket. Nothing Beacon sends ever goes to the socket: the
  reply itself only arrives through the hook. It exits on its own once no session needs it.

Standard library only and Python 3.9 compatible, like the reporter. Needs ``fcntl`` (macOS,
Linux); without it nothing is tracked and replies arrive at the next hook, as before.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

# The only text the wake-up ever sends; the same words as omp's extension.
WAKE_TEXT = "[Beacon] The operator replied to this session in the Beacon panel; the reply follows."

POLL_SECONDS = 3.0
# At most one wake-up per session in this time, whatever ids Beacon names.
WAKE_SPACING_SECONDS = 30.0
# How long the watcher stays when every session it knows is busy: a busy session starts a new
# watcher at its next Stop anyway, so this only saves restarting one between two turns.
GRACE_SECONDS = 60.0
POST_TIMEOUT_SECONDS = 2.0
# A session file no hook has touched for this long belongs to a session that is long gone, even
# if its process id was reused by another program of this user.
MAX_RECORD_AGE_SECONDS = 7 * 24 * 3600
REFRESH_SECONDS = 3600  # how often an unchanged session file is rewritten anyway
MAX_WOKEN_IDS = 50  # remembered per session, so nothing here grows without limit
MAX_SESSION_ID = 200  # Beacon's own bound
MAX_FAILED_PASSES = 20  # one minute of passes that all fail: give up rather than spin forever
MAX_TOKEN = 512
# sun_path is 104 bytes on macOS (108 on Linux); Claude Code itself keeps under that.
MAX_SOCKET_PATH = 103
# Only an interactive terminal session is woken: `claude -p` (`sdk-cli`) binds an inbox too, but
# it ends after its prompt, and an unasked turn in a scripted run would change what it does.
# Other front ends (the IDE extensions, the desktop app) keep the hook-time delivery.
INTERACTIVE_ENTRYPOINT = "cli"

# What each hook says about the session. A turn ends with Stop; SessionStart leaves a fresh,
# resumed or cleared session waiting for input. A compaction can run in the middle of a turn, so
# SessionStart for it changes nothing. StopFailure (an API error ended the turn) stays busy: a
# turn started for a reply would likely fail the same way and use the reply up. Notification
# also fires while idle ("waiting for your input"), so it changes nothing either.
IDLE_HOOKS = frozenset({"Stop", "SessionStart"})
IDLE_SESSION_SOURCES = frozenset({"startup", "resume", "clear"})
BUSY_HOOKS = frozenset(
    {
        "UserPromptSubmit",
        "PreToolUse",
        "PostToolUse",
        "PostToolUseFailure",
        "PermissionRequest",
        "StopFailure",
    }
)

SESSION_SUFFIX = ".session"
WOKEN_SUFFIX = ".woken"
LOCK_NAME = "watcher.lock"

# What a post to a socket came to.
SENT = "sent"
GONE = "gone"  # nobody listens there any more: the session ended
FAILED = "failed"  # could not connect for another reason; tried again after the spacing


# --- files ---------------------------------------------------------------------


def session_key(session_id: str) -> str:
    """A file name for ``session_id``, which may hold any character."""
    return hashlib.sha256(session_id.encode()).hexdigest()[:32]


def private_dir(run_dir: Path, create: bool) -> bool:
    """True when ``run_dir`` is a real directory of this user that only this user can enter.

    It holds the sessions' inbox tokens, so a symlink or another user's directory is refused,
    and a mode that a umask widened is narrowed back to 0700.
    """
    if create:
        # ~/.beacon is made 0700 by `install`; made here only for a hand-wired setup.
        with contextlib.suppress(FileExistsError):
            run_dir.parent.mkdir(mode=0o700, parents=True)
        with contextlib.suppress(FileExistsError):
            run_dir.mkdir(mode=0o700)
    try:
        info = os.lstat(run_dir)
    except OSError:
        return False
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        return False
    if info.st_mode & 0o077:
        os.chmod(run_dir, 0o700)
    return True


def write_private_json(path: Path, data: dict[str, Any]) -> None:
    """Replace ``path`` with ``data`` in one step, mode 0600 from the moment it exists."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    with contextlib.suppress(FileNotFoundError):
        tmp.unlink()  # left behind by a process that died; the pid is ours now
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def forget_session(run_dir: Path, key: str) -> None:
    for suffix in (SESSION_SUFFIX, WOKEN_SUFFIX):
        with contextlib.suppress(FileNotFoundError):
            (run_dir / (key + suffix)).unlink()


def socket_identity(path: str) -> list[int] | None:
    """(device, inode) of the socket at ``path`` if it is a socket of this user, else None.

    A new Claude Code process that binds the same path makes a new socket, so a changed identity
    means the session that was remembered is gone.
    """
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
        return None
    return [info.st_dev, info.st_ino]


def _valid_record(data: dict[str, Any] | None) -> bool:
    if data is None:
        return False
    identity = data.get("socket_id")
    return (
        isinstance(data.get("session_id"), str)
        and isinstance(data.get("socket"), str)
        and isinstance(data.get("token"), str)
        and isinstance(data.get("pid"), int)
        and isinstance(data.get("idle"), bool)
        and isinstance(data.get("at"), (int, float))
        and isinstance(identity, list)
        and len(identity) == 2
        and all(isinstance(n, int) for n in identity)
    )


def load_session(run_dir: Path, key: str) -> dict[str, Any] | None:
    data = read_json(run_dir / (key + SESSION_SUFFIX))
    return data if _valid_record(data) else None


# --- hook side -------------------------------------------------------------------


def _usable_inbox(env: Any) -> tuple[str, str] | None:
    """The session's socket and token from Claude Code's environment, if it is one to wake."""
    if env.get("CLAUDE_CODE_ENTRYPOINT") != INTERACTIVE_ENTRYPOINT:
        return None
    path = env.get("CLAUDE_CODE_MESSAGING_SOCKET") or ""
    token = env.get("CLAUDE_CODE_MESSAGING_TOKEN") or ""
    if not os.path.isabs(path) or len(path.encode()) > MAX_SOCKET_PATH:
        return None
    if not 0 < len(token) <= MAX_TOKEN:
        return None
    return path, token


def _next_idle(hook_type: str, payload: dict[str, Any], before: bool, continues: bool) -> bool:
    if hook_type == "Stop":
        # A Stop whose answer from Beacon continues the turn is not the end of it.
        return not continues
    if hook_type == "SessionStart":
        return True if payload.get("source") in IDLE_SESSION_SOURCES else before
    if hook_type in BUSY_HOOKS:
        return False
    return before


def note_hook(
    run_dir: Path,
    hook_type: str,
    payload: dict[str, Any],
    env: Any,
    *,
    wanted: bool,
    agent_pid: int | None,
    continues: bool = False,
    now: float | None = None,
) -> bool:
    """Remember what this hook says about its session; True when the session is now idle.

    ``wanted``: this machine takes replies from Beacon (directives on, Claude Code). Otherwise,
    and for a session without a usable inbox, whatever was remembered is forgotten.
    ``agent_pid``: the Claude Code process that ran the hook. ``continues``: Beacon's answer to
    this hook goes on with the turn.

    A session id that comes back (``claude --resume``) gets the new process's socket and token
    from its SessionStart; two processes on one session id are remembered as the one whose hook
    ran last. Two sessions in one directory are two session ids, so they never mix.
    """
    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not 0 < len(session_id) <= MAX_SESSION_ID:
        return False
    key = session_key(session_id)
    inbox = _usable_inbox(env)
    if hook_type == "SessionEnd" or not wanted or inbox is None or not agent_pid:
        if (run_dir / (key + SESSION_SUFFIX)).exists():
            forget_session(run_dir, key)
        return False
    path, token = inbox
    identity = socket_identity(path)
    if identity is None:
        return False

    before = load_session(run_dir, key)
    idle = _next_idle(hook_type, payload, bool(before and before["idle"]), continues)
    record = {
        "session_id": session_id,
        "socket": path,
        "token": token,
        "socket_id": identity,
        "pid": agent_pid,
        "idle": idle,
    }
    # Most hooks are tool calls in a busy session that is already remembered as busy: nothing
    # to write then, except once an hour to show the session is alive.
    stamp = time.time() if now is None else now
    if (
        before is not None
        and {k: before.get(k) for k in record} == record
        and stamp - before["at"] < REFRESH_SECONDS
    ):
        return idle
    if not private_dir(run_dir, create=True):
        return False
    write_private_json(run_dir / (key + SESSION_SUFFIX), {**record, "at": stamp})
    return idle


def _try_lock(run_dir: Path) -> Any:
    """The watcher's lock file, locked, or None when a watcher holds it already.

    flock belongs to the open file: the kernel releases it when the holder exits, however it
    exits, so a killed watcher never leaves a lock behind.
    """
    import fcntl  # not on Windows, where nothing here runs

    fd = os.open(run_dir / LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    handle = os.fdopen(fd, "r+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def watcher_running(run_dir: Path) -> bool:
    lock = _try_lock(run_dir)
    if lock is None:
        return True
    lock.close()  # closing releases the lock
    return False


def ensure_watcher(run_dir: Path, argv: list[str], env: dict[str, str]) -> None:
    """Start the watcher, detached, unless one runs; never waits for it.

    Its own session (setsid) keeps it alive when the terminal that started Claude Code closes:
    it serves every session of this user, not just this one. It inherits no pipe of the hook,
    so Claude Code does not wait for it either.
    """
    if watcher_running(run_dir):
        return
    subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        start_new_session=True,
        cwd="/",
        env=env,
    )


# --- watcher -----------------------------------------------------------------------


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return False  # another user's process: ours has ended and the number was reused
    except OSError:
        return True
    return True


def wake_lines(token: str) -> bytes:
    """What is written to the socket: the auth line, then the one fixed message.

    Claude Code reads one JSON object per line. The auth line proves the message comes from the
    session's own side (a hook's child) even though the watcher is detached from it; without it a
    session that bypasses permission prompts would hold the message for approval.
    """
    auth = {"type": "auth", "token": token}
    message = {"type": "user", "message": {"role": "user", "content": WAKE_TEXT}}
    return (json.dumps(auth) + "\n" + json.dumps(message) + "\n").encode()


def post_wake(path: str, token: str, timeout: float = POST_TIMEOUT_SECONDS) -> str:
    """Post the wake-up to the inbox at ``path``: SENT, GONE or FAILED.

    Once connected, it counts as sent whatever happens next: Claude Code may have read it, and
    one wake-up too few is better than two. With ``crossSessionInbound`` set to ``hold`` or
    ``refuse`` Claude Code reads it and holds or drops it without telling us; that is SENT too, so
    the reply's id is not tried again and the reply comes with the next hook.
    """
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        try:
            sock.connect(path)
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ECONNREFUSED, errno.ENOTSOCK):
                return GONE
            return FAILED
        with contextlib.suppress(OSError):
            sock.sendall(wake_lines(token))
            sock.shutdown(socket.SHUT_WR)
            sock.recv(1)  # Claude Code closes the connection once it has read the lines
        return SENT


class Watcher:
    """One pass at a time over the remembered sessions (``step``); everything injectable."""

    def __init__(
        self,
        run_dir: Path,
        waiting: Callable[[str], list[str]],
        *,
        clock: Callable[[], float] = time.time,
        post: Callable[[str, str], str] = post_wake,
        alive: Callable[[int], bool] = pid_alive,
    ) -> None:
        self.run_dir = run_dir
        self.waiting = waiting
        self.clock = clock
        self.post = post
        self.alive = alive
        self.needed_at = clock()

    def step(self) -> bool:
        """Look at every session once; False when the watcher is no longer needed."""
        now = self.clock()
        if not private_dir(self.run_dir, create=False):
            return False  # uninstalled, or replaced by something we will not trust
        keys = [p.name[: -len(SESSION_SUFFIX)] for p in self.run_dir.glob("*" + SESSION_SUFFIX)]
        self._sweep(set(keys), now)
        live = 0
        for key in sorted(keys):
            record = load_session(self.run_dir, key)
            if record is None or self._stale(record, now):
                forget_session(self.run_dir, key)
                continue
            live += 1
            if record["idle"]:
                self.needed_at = now
                self._consider(key, record, now)
        if live == 0:
            return False  # a session's next SessionStart or Stop starts a watcher again
        return now - self.needed_at < GRACE_SECONDS

    def _sweep(self, keys: set[str], now: float) -> None:
        """Remove what an ended session or a killed writer left behind."""
        for path in self.run_dir.glob("*" + WOKEN_SUFFIX):
            if path.name[: -len(WOKEN_SUFFIX)] not in keys:
                with contextlib.suppress(FileNotFoundError):
                    path.unlink()
        for path in self.run_dir.glob("*.tmp"):
            with contextlib.suppress(OSError):
                if now - path.stat().st_mtime > 60:
                    path.unlink()

    def _stale(self, record: dict[str, Any], now: float) -> bool:
        return (
            now - record["at"] > MAX_RECORD_AGE_SECONDS
            or not self.alive(record["pid"])
            or socket_identity(record["socket"]) != record["socket_id"]
        )

    def _consider(self, key: str, record: dict[str, Any], now: float) -> None:
        woken = read_json(self.run_dir / (key + WOKEN_SUFFIX)) or {}
        ids = woken.get("ids")
        known = [i for i in ids if isinstance(i, str)] if isinstance(ids, list) else []
        last = woken.get("at")
        last = last if isinstance(last, (int, float)) and last <= now else None
        if last is not None and now - last < WAKE_SPACING_SECONDS:
            return  # nothing could be sent now, so Beacon is not even asked
        try:
            fresh = [i for i in self.waiting(record["session_id"]) if i not in known]
        except Exception:
            return
        if not fresh:
            return
        # Looked at again: a prompt typed meanwhile, or the session's end, wins over a wake-up.
        current = load_session(self.run_dir, key)
        if current is None or not current["idle"] or current["token"] != record["token"]:
            return
        if socket_identity(current["socket"]) != current["socket_id"]:
            forget_session(self.run_dir, key)
            return
        outcome = self.post(current["socket"], current["token"])
        if outcome == GONE:
            forget_session(self.run_dir, key)
            return
        if outcome == SENT:
            known = (known + fresh)[-MAX_WOKEN_IDS:]
        write_private_json(self.run_dir / (key + WOKEN_SUFFIX), {"ids": known, "at": now})

    def run(self, sleep: Callable[[float], None] = time.sleep) -> bool:
        """Pass after pass until no session needs the watcher: True then, False when it gave
        up because passes kept failing (a disk that stays full, a file it cannot remove)."""
        failures = 0
        while True:
            try:
                needed = self.step()
                failures = 0
            except Exception:
                failures += 1
                if failures >= MAX_FAILED_PASSES:
                    return False
                needed = True  # one bad pass (a file mid-write, say): try the next one
            if not needed:
                return True
            sleep(POLL_SECONDS)


def any_idle(run_dir: Path) -> bool:
    for path in run_dir.glob("*" + SESSION_SUFFIX):
        record = load_session(run_dir, path.name[: -len(SESSION_SUFFIX)])
        if record is not None and record["idle"]:
            return True
    return False


@contextlib.contextmanager
def _held(lock: Any) -> Iterator[None]:
    try:
        lock.seek(0)
        lock.truncate()
        lock.write(str(os.getpid()))  # for `uninstall`, which stops the watcher
        lock.flush()
        yield
    finally:
        lock.close()


def watch(run_dir: Path, waiting: Callable[[str], list[str]]) -> None:
    """The watcher process: one per user, however many sessions there are.

    One per user rather than one per session: a single lock, one process and one Beacon
    request per idle session every few seconds, and the sessions are plain files any watcher can
    pick up. A hook that finds the lock held starts nothing.
    """
    while True:
        if not private_dir(run_dir, create=False):
            return
        lock = _try_lock(run_dir)
        if lock is None:
            return  # another watcher has it
        with _held(lock):
            if not Watcher(run_dir, waiting).run():
                return
        # A hook that found the lock still held a moment ago started nothing; if its session is
        # idle, keep watching (or let the watcher it started after all take over).
        if not any_idle(run_dir):
            return


def stop(run_dir: Path) -> bool:
    """Stop a running watcher and delete ``run_dir``; True if there was anything to remove."""
    if not run_dir.exists():
        return False
    lock_path = run_dir / LOCK_NAME
    if lock_path.exists() and watcher_running(run_dir):
        with contextlib.suppress(OSError, ValueError):
            pid = int(lock_path.read_text().strip())
            os.kill(pid, signal.SIGTERM)
    # A watcher that was not stopped (no pid written yet) exits at its next pass: the directory
    # is gone.
    shutil.rmtree(run_dir, ignore_errors=True)
    return True
