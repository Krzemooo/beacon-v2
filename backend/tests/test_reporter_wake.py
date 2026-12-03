"""beacon_wake.py: waking an idle Claude Code session when an operator's reply waits for it.

Like the reporter, it is a standalone script, so it is loaded from its file. Unit tests drive the
hook side and the watcher with an injected clock, Beacon answer and socket post; the end-to-end
tests run the real hook wrapper, which starts the real watcher against a fake Beacon and a fake
Claude Code inbox (a Unix socket that records what it receives).
"""

import contextlib
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPORTER_DIR = Path(__file__).resolve().parents[2] / "reporter"
REPORTER = REPORTER_DIR / "beacon_reporter.py"
HOOK = REPORTER_DIR / "beacon-hook.sh"

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Unix sockets and fcntl only")


@pytest.fixture(scope="module")
def wake() -> ModuleType:
    spec = importlib.util.spec_from_file_location("beacon_wake", REPORTER_DIR / "beacon_wake.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Inbox:
    """A stand-in for a Claude Code session's inbox: a listening Unix socket that keeps
    everything each connection sends, then closes it as Claude Code does."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.received: list[bytes] = []
        self.arrived = threading.Event()
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(path)
        self.server.listen()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return  # closed
            with conn:
                data = b""
                while chunk := conn.recv(4096):
                    data += chunk
            self.received.append(data)
            self.arrived.set()

    def close(self) -> None:
        self.server.close()


@pytest.fixture
def short_dir() -> Iterator[Path]:
    # A socket path must stay under ~104 bytes; pytest's tmp_path on macOS does not. Resolved
    # (on macOS /tmp is a symlink to /private/tmp), as the watcher remembers the resolved path.
    path = Path(os.path.realpath(tempfile.mkdtemp(prefix="bw", dir="/tmp")))
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def inbox(short_dir: Path) -> Iterator[Inbox]:
    box = Inbox(str(short_dir / "1.sock"))
    yield box
    box.close()


@pytest.fixture
def run_dir(tmp_path: Path) -> Path:
    return tmp_path / ".beacon" / "run"


def _env(inbox: Inbox, **extra: str) -> dict[str, str]:
    return {
        "CLAUDE_CODE_ENTRYPOINT": "cli",
        "CLAUDE_CODE_MESSAGING_SOCKET": inbox.path,
        "CLAUDE_CODE_MESSAGING_TOKEN": "tok-123",
        **extra,
    }


def _note(
    wake: ModuleType,
    run_dir: Path,
    inbox: Inbox,
    hook: str,
    session: str = "s-1",
    **payload: object,
) -> bool:
    result: bool = wake.note_hook(
        run_dir,
        hook,
        {"session_id": session, **payload},
        _env(inbox),
        wanted=True,
        agent_pid=os.getpid(),
    )
    return result


def _record(wake: ModuleType, run_dir: Path, session: str = "s-1") -> Any:
    return wake.load_session(run_dir, wake.session_key(session))


# --- the hook side: what each hook says about the session -----------------------------


def test_a_stop_marks_the_session_idle_and_a_tool_call_busy(
    wake: ModuleType, run_dir: Path, inbox: Inbox
) -> None:
    assert _note(wake, run_dir, inbox, "Stop") is True
    record = _record(wake, run_dir)
    assert record is not None
    assert (record["idle"], record["socket"], record["token"], record["pid"]) == (
        True,
        inbox.path,
        "tok-123",
        os.getpid(),
    )

    assert _note(wake, run_dir, inbox, "PreToolUse") is False
    assert _record(wake, run_dir)["idle"] is False
    assert _note(wake, run_dir, inbox, "UserPromptSubmit") is False


@pytest.mark.parametrize("source", ["startup", "resume", "clear"])
def test_a_session_waiting_for_its_first_prompt_is_idle(
    wake: ModuleType, run_dir: Path, inbox: Inbox, source: str
) -> None:
    assert _note(wake, run_dir, inbox, "SessionStart", source=source) is True


def test_compaction_and_notifications_change_nothing(
    wake: ModuleType, run_dir: Path, inbox: Inbox
) -> None:
    # A compaction can run mid-turn; "waiting for your input" notifications come while idle.
    _note(wake, run_dir, inbox, "PreToolUse")
    assert _note(wake, run_dir, inbox, "SessionStart", source="compact") is False
    _note(wake, run_dir, inbox, "Stop")
    assert _note(wake, run_dir, inbox, "Notification", notification_type="idle_prompt") is True
    assert _note(wake, run_dir, inbox, "SessionStart", source="compact") is True


def test_a_stop_whose_answer_goes_on_with_the_turn_is_not_idle(
    wake: ModuleType, run_dir: Path, inbox: Inbox
) -> None:
    payload = {"session_id": "s-1"}
    idle = wake.note_hook(
        run_dir, "Stop", payload, _env(inbox), wanted=True, agent_pid=1234, continues=True
    )
    assert idle is False


def test_a_failed_turn_stays_busy(wake: ModuleType, run_dir: Path, inbox: Inbox) -> None:
    _note(wake, run_dir, inbox, "Stop")
    assert _note(wake, run_dir, inbox, "StopFailure") is False


def test_session_end_forgets_the_session_and_its_token(
    wake: ModuleType, run_dir: Path, inbox: Inbox
) -> None:
    _note(wake, run_dir, inbox, "Stop")
    key = wake.session_key("s-1")
    wake.write_private_json(run_dir / f"{key}.woken", {"ids": ["m1"], "at": 1.0})

    assert _note(wake, run_dir, inbox, "SessionEnd") is False

    assert sorted(p.name for p in run_dir.iterdir()) == []


def test_the_run_directory_and_its_files_are_private(
    wake: ModuleType, run_dir: Path, inbox: Inbox
) -> None:
    _note(wake, run_dir, inbox, "Stop")
    [session] = run_dir.glob("*.session")

    assert run_dir.stat().st_mode & 0o777 == 0o700
    assert session.stat().st_mode & 0o777 == 0o600
    assert "tok-123" in session.read_text()


def test_a_widened_run_directory_is_narrowed_and_a_symlink_refused(
    wake: ModuleType, tmp_path: Path, inbox: Inbox
) -> None:
    widened = tmp_path / "widened"
    widened.mkdir(mode=0o755)
    widened.chmod(0o755)
    assert wake.private_dir(widened, create=False) is True
    assert widened.stat().st_mode & 0o777 == 0o700

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(elsewhere)
    assert _note(wake, link, inbox, "Stop") is False
    assert list(elsewhere.iterdir()) == []


@pytest.mark.parametrize(
    "change",
    [
        {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"},  # claude -p: ends after its prompt
        {"CLAUDE_CODE_ENTRYPOINT": "claude-vscode"},
        {"CLAUDE_CODE_ENTRYPOINT": ""},
        {"CLAUDE_CODE_MESSAGING_SOCKET": ""},  # an older Claude Code, or bare mode
        {"CLAUDE_CODE_MESSAGING_TOKEN": ""},
        {"CLAUDE_CODE_MESSAGING_SOCKET": "relative.sock"},
        {"CLAUDE_CODE_MESSAGING_SOCKET": "/tmp/" + "x" * 120},
        {"CLAUDE_CODE_MESSAGING_TOKEN": "t" * 513},
    ],
    ids=[
        "print-mode",
        "ide",
        "no-entrypoint",
        "no-socket",
        "no-token",
        "relative-socket",
        "long-socket",
        "long-token",
    ],
)
def test_a_session_without_a_usable_inbox_is_not_remembered(
    wake: ModuleType, run_dir: Path, inbox: Inbox, change: dict[str, str]
) -> None:
    _note(wake, run_dir, inbox, "Stop")  # remembered before, so it must also be forgotten
    env = {**_env(inbox), **change}

    idle = wake.note_hook(run_dir, "Stop", {"session_id": "s-1"}, env, wanted=True, agent_pid=1)

    assert idle is False
    assert _record(wake, run_dir) is None


def test_a_path_that_is_not_a_socket_is_not_remembered(
    wake: ModuleType, run_dir: Path, short_dir: Path
) -> None:
    plain = short_dir / "plain"
    plain.write_text("")
    env = {
        "CLAUDE_CODE_ENTRYPOINT": "cli",
        "CLAUDE_CODE_MESSAGING_SOCKET": str(plain),
        "CLAUDE_CODE_MESSAGING_TOKEN": "t",
    }
    idle = wake.note_hook(run_dir, "Stop", {"session_id": "s"}, env, wanted=True, agent_pid=1)
    assert idle is False
    assert not run_dir.exists()


@pytest.mark.parametrize(
    ("wanted", "agent_pid", "session_id"),
    [(False, 1234, "s-1"), (True, None, "s-1"), (True, 1234, ""), (True, 1234, "s" * 201)],
    ids=["directives-off", "no-agent-process", "empty-session-id", "long-session-id"],
)
def test_nothing_is_remembered_unless_the_session_qualifies(
    wake: ModuleType,
    run_dir: Path,
    inbox: Inbox,
    wanted: bool,
    agent_pid: int | None,
    session_id: str,
) -> None:
    if session_id == "s-1":
        _note(wake, run_dir, inbox, "Stop")
    idle = wake.note_hook(
        run_dir, "Stop", {"session_id": session_id}, _env(inbox), wanted=wanted, agent_pid=agent_pid
    )
    assert idle is False
    assert list(run_dir.glob("*.session")) == []


def test_a_resumed_session_id_takes_the_new_processes_inbox(
    wake: ModuleType, run_dir: Path, inbox: Inbox, short_dir: Path
) -> None:
    _note(wake, run_dir, inbox, "Stop")
    second = Inbox(str(short_dir / "2.sock"))
    try:
        env = {**_env(second), "CLAUDE_CODE_MESSAGING_TOKEN": "tok-456"}
        payload = {"session_id": "s-1", "source": "resume"}
        wake.note_hook(run_dir, "SessionStart", payload, env, wanted=True, agent_pid=4321)
    finally:
        second.close()
    record = _record(wake, run_dir)
    assert record is not None
    assert (record["socket"], record["token"], record["pid"]) == (second.path, "tok-456", 4321)


def test_two_sessions_in_one_directory_are_remembered_apart(
    wake: ModuleType, run_dir: Path, inbox: Inbox
) -> None:
    _note(wake, run_dir, inbox, "Stop", session="a", cwd="/work")
    _note(wake, run_dir, inbox, "PreToolUse", session="b", cwd="/work")

    assert _record(wake, run_dir, "a")["idle"] is True
    assert _record(wake, run_dir, "b")["idle"] is False


def test_a_tool_call_in_a_busy_session_writes_nothing(
    wake: ModuleType, run_dir: Path, inbox: Inbox
) -> None:
    _note(wake, run_dir, inbox, "PreToolUse")
    [session] = run_dir.glob("*.session")
    before = session.stat().st_mtime_ns
    inode = session.stat().st_ino

    _note(wake, run_dir, inbox, "PostToolUse")

    assert (session.stat().st_mtime_ns, session.stat().st_ino) == (before, inode)


# --- the watcher ---------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


class Beacon:
    """The watcher's question to Beacon, answered from ``ids`` and counted."""

    def __init__(self) -> None:
        self.ids: list[str] = []
        self.asked: list[str] = []
        self.before_answer: Callable[[], None] | None = None

    def __call__(self, session_id: str) -> list[str]:
        self.asked.append(session_id)
        if self.before_answer:
            self.before_answer()
        return list(self.ids)


class Posts:
    """The socket post, recorded; answers ``outcome``."""

    def __init__(self, outcome: str = "sent") -> None:
        self.outcome = outcome
        self.calls: list[tuple[str, str]] = []

    def __call__(self, path: str, token: str) -> str:
        self.calls.append((path, token))
        return self.outcome


def _watcher(
    wake: ModuleType,
    run_dir: Path,
    clock: Clock,
    beacon: Beacon,
    posts: Posts,
    alive: Callable[[int], bool] = lambda pid: True,
) -> Any:
    return wake.Watcher(run_dir, beacon, clock=clock, post=posts, alive=alive)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def beacon() -> Beacon:
    return Beacon()


@pytest.fixture
def posts() -> Posts:
    return Posts()


def test_an_idle_session_is_woken_once_per_reply(
    wake: ModuleType, run_dir: Path, inbox: Inbox, clock: Clock, beacon: Beacon, posts: Posts
) -> None:
    _note(wake, run_dir, inbox, "Stop")
    watcher = _watcher(wake, run_dir, clock, beacon, posts)

    assert watcher.step() is True
    assert (beacon.asked, posts.calls) == (["s-1"], [])  # nothing waits

    beacon.ids = ["m1"]
    watcher.step()
    assert posts.calls == [(inbox.path, "tok-123")]

    clock.now += 600
    watcher.step()
    assert len(posts.calls) == 1  # the same reply never wakes twice


def test_wake_ups_are_spaced_and_beacon_is_not_asked_in_between(
    wake: ModuleType, run_dir: Path, inbox: Inbox, clock: Clock, beacon: Beacon, posts: Posts
) -> None:
    _note(wake, run_dir, inbox, "Stop")
    watcher = _watcher(wake, run_dir, clock, beacon, posts)
    beacon.ids = ["m1"]
    watcher.step()

    beacon.ids = ["m1", "m2"]
    beacon.asked.clear()
    clock.now += wake.WAKE_SPACING_SECONDS - 1
    watcher.step()
    assert (beacon.asked, len(posts.calls)) == ([], 1)

    clock.now += 1
    watcher.step()
    assert len(posts.calls) == 2


def test_a_busy_session_is_never_asked_about(
    wake: ModuleType, run_dir: Path, inbox: Inbox, clock: Clock, beacon: Beacon, posts: Posts
) -> None:
    _note(wake, run_dir, inbox, "UserPromptSubmit")
    beacon.ids = ["m1"]

    _watcher(wake, run_dir, clock, beacon, posts).step()

    assert (beacon.asked, posts.calls) == ([], [])


def test_a_prompt_typed_while_beacon_answers_wins(
    wake: ModuleType, run_dir: Path, inbox: Inbox, clock: Clock, beacon: Beacon, posts: Posts
) -> None:
    _note(wake, run_dir, inbox, "Stop")
    beacon.ids = ["m1"]
    beacon.before_answer = lambda: _note(wake, run_dir, inbox, "UserPromptSubmit")

    _watcher(wake, run_dir, clock, beacon, posts).step()

    assert posts.calls == []  # the typed prompt's own hook brings the reply


def test_a_failing_question_to_beacon_means_nothing_waits(
    wake: ModuleType, run_dir: Path, inbox: Inbox, clock: Clock, posts: Posts
) -> None:
    _note(wake, run_dir, inbox, "Stop")

    def down(session_id: str) -> list[str]:
        raise OSError("connection refused")

    watcher = wake.Watcher(run_dir, down, clock=clock, post=posts, alive=lambda pid: True)
    assert watcher.step() is True
    assert posts.calls == []


def test_a_post_that_could_not_connect_is_tried_again_after_the_spacing(
    wake: ModuleType, run_dir: Path, inbox: Inbox, clock: Clock, beacon: Beacon
) -> None:
    _note(wake, run_dir, inbox, "Stop")
    posts = Posts(outcome=wake.FAILED)
    watcher = _watcher(wake, run_dir, clock, beacon, posts)
    beacon.ids = ["m1"]

    watcher.step()
    clock.now += 5
    watcher.step()
    assert len(posts.calls) == 1

    clock.now += wake.WAKE_SPACING_SECONDS
    watcher.step()
    assert len(posts.calls) == 2


def test_a_held_or_refused_wake_up_is_not_repeated(
    wake: ModuleType, run_dir: Path, inbox: Inbox, clock: Clock, beacon: Beacon, posts: Posts
) -> None:
    # With crossSessionInbound hold or refuse Claude Code reads the message and says nothing
    # back: the post is "sent", the reply stays waiting, and nothing is posted again for it.
    _note(wake, run_dir, inbox, "Stop")
    watcher = _watcher(wake, run_dir, clock, beacon, posts)
    beacon.ids = ["m1"]
    for _ in range(20):
        watcher.step()
        clock.now += wake.POLL_SECONDS
    assert len(posts.calls) == 1
    woken = json.loads((run_dir / f"{wake.session_key('s-1')}.woken").read_text())
    assert woken["ids"] == ["m1"]
    assert (run_dir / f"{wake.session_key('s-1')}.woken").stat().st_mode & 0o777 == 0o600


def test_remembered_ids_are_bounded(
    wake: ModuleType, run_dir: Path, inbox: Inbox, clock: Clock, beacon: Beacon, posts: Posts
) -> None:
    _note(wake, run_dir, inbox, "Stop")
    watcher = _watcher(wake, run_dir, clock, beacon, posts)
    for n in range(wake.MAX_WOKEN_IDS + 5):
        beacon.ids = [f"m{n}"]
        watcher.step()
        clock.now += wake.WAKE_SPACING_SECONDS
    woken = json.loads((run_dir / f"{wake.session_key('s-1')}.woken").read_text())
    assert len(woken["ids"]) == wake.MAX_WOKEN_IDS
    assert woken["ids"][-1] == f"m{wake.MAX_WOKEN_IDS + 4}"


def test_a_session_whose_process_is_gone_is_forgotten(
    wake: ModuleType, run_dir: Path, inbox: Inbox, clock: Clock, beacon: Beacon, posts: Posts
) -> None:
    _note(wake, run_dir, inbox, "Stop")
    beacon.ids = ["m1"]
    watcher = _watcher(wake, run_dir, clock, beacon, posts, alive=lambda pid: False)

    assert watcher.step() is False

    assert (beacon.asked, posts.calls) == ([], [])
    assert list(run_dir.glob("*.session")) == []


def test_a_socket_bound_again_by_another_process_is_not_posted_to(
    wake: ModuleType,
    run_dir: Path,
    short_dir: Path,
    clock: Clock,
    beacon: Beacon,
    posts: Posts,
) -> None:
    # The session crashed and left its socket file; a new process bound the same path. Its
    # socket is a different file, and the token remembered is not its token.
    first = Inbox(str(short_dir / "same.sock"))
    _note(wake, run_dir, first, "Stop")
    first.close()
    os.unlink(first.path)
    second = Inbox(first.path)
    try:
        beacon.ids = ["m1"]
        _watcher(wake, run_dir, clock, beacon, posts).step()
    finally:
        second.close()
    assert posts.calls == []
    assert list(run_dir.glob("*.session")) == []


def test_an_inbox_nobody_listens_on_any_more_is_forgotten(
    wake: ModuleType, run_dir: Path, inbox: Inbox, clock: Clock, beacon: Beacon
) -> None:
    _note(wake, run_dir, inbox, "Stop")
    posts = Posts(outcome=wake.GONE)
    beacon.ids = ["m1"]

    _watcher(wake, run_dir, clock, beacon, posts).step()

    assert list(run_dir.iterdir()) == []


def test_the_watcher_leaves_when_no_session_is_left(
    wake: ModuleType, run_dir: Path, inbox: Inbox, clock: Clock, beacon: Beacon, posts: Posts
) -> None:
    _note(wake, run_dir, inbox, "Stop")
    watcher = _watcher(wake, run_dir, clock, beacon, posts)
    assert watcher.step() is True

    _note(wake, run_dir, inbox, "SessionEnd")
    assert watcher.step() is False


def test_the_watcher_stays_a_grace_period_while_every_session_is_busy(
    wake: ModuleType, run_dir: Path, inbox: Inbox, clock: Clock, beacon: Beacon, posts: Posts
) -> None:
    _note(wake, run_dir, inbox, "Stop")
    watcher = _watcher(wake, run_dir, clock, beacon, posts)
    watcher.step()
    _note(wake, run_dir, inbox, "UserPromptSubmit")

    clock.now += wake.GRACE_SECONDS - 1
    assert watcher.step() is True
    clock.now += 1
    assert watcher.step() is False


def test_the_watcher_leaves_when_its_directory_is_removed(
    wake: ModuleType, run_dir: Path, inbox: Inbox, clock: Clock, beacon: Beacon, posts: Posts
) -> None:
    _note(wake, run_dir, inbox, "Stop")
    watcher = _watcher(wake, run_dir, clock, beacon, posts)
    shutil.rmtree(run_dir)
    assert watcher.step() is False


def test_the_watcher_gives_up_when_every_pass_fails(
    wake: ModuleType, run_dir: Path, inbox: Inbox, clock: Clock, beacon: Beacon, posts: Posts
) -> None:
    watcher = _watcher(wake, run_dir, clock, beacon, posts)
    passes = []

    def broken() -> bool:
        passes.append(1)
        raise OSError("disk full")

    watcher.step = broken
    assert watcher.run(sleep=lambda seconds: None) is False
    assert len(passes) == wake.MAX_FAILED_PASSES


def test_leftovers_of_ended_sessions_are_swept(
    wake: ModuleType, run_dir: Path, inbox: Inbox, clock: Clock, beacon: Beacon, posts: Posts
) -> None:
    _note(wake, run_dir, inbox, "Stop")
    orphan = run_dir / f"{wake.session_key('gone')}.woken"
    orphan.write_text("{}")
    stale_tmp = run_dir / "x.session.99.tmp"
    stale_tmp.write_text("{}")
    os.utime(stale_tmp, (clock.now - 120, clock.now - 120))

    _watcher(wake, run_dir, clock, beacon, posts).step()

    assert not orphan.exists() and not stale_tmp.exists()
    assert len(list(run_dir.glob("*.session"))) == 1


def test_one_watcher_per_user(wake: ModuleType, run_dir: Path, inbox: Inbox) -> None:
    _note(wake, run_dir, inbox, "Stop")
    lock = wake._try_lock(run_dir)
    try:
        assert wake.watcher_running(run_dir) is True
        asked: list[str] = []
        wake.watch(run_dir, lambda session_id: asked.append(session_id) or [])
        assert asked == []  # returned at once: another watcher holds the lock
    finally:
        lock.close()
    assert wake.watcher_running(run_dir) is False


# --- the post itself, against a real Unix socket ------------------------------------


def test_the_inbox_receives_the_auth_line_and_the_fixed_text_only(
    wake: ModuleType, inbox: Inbox
) -> None:
    assert wake.post_wake(inbox.path, "tok-123") == wake.SENT
    assert inbox.arrived.wait(5)

    [data] = inbox.received
    lines = data.decode().split("\n")
    assert lines[-1] == ""  # every line ends with a newline
    assert [json.loads(line) for line in lines[:-1]] == [
        {"type": "auth", "token": "tok-123"},
        {"type": "user", "message": {"role": "user", "content": wake.WAKE_TEXT}},
    ]


def test_an_inbox_that_is_gone_says_so(wake: ModuleType, short_dir: Path) -> None:
    assert wake.post_wake(str(short_dir / "missing.sock"), "t") == wake.GONE

    # A crashed session: the socket file stays, nobody listens. Bound and closed without a
    # thread inside accept(): on Linux a listener another thread still waits on keeps accepting
    # connections after close(), which made this test depend on timing.
    crashed = str(short_dir / "crashed.sock")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stale:
        stale.bind(crashed)
    assert wake.post_wake(crashed, "t") == wake.GONE


# --- end to end: the hook wrapper starts the real watcher ---------------------------


class FakeBeacon:
    """Answers the waiting question with ``ids`` and every event with 204; records requests."""

    def __init__(self) -> None:
        import http.server

        owner = self
        self.ids: list[str] = []
        self.seen: list[tuple[str, str, str]] = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 (the stdlib's naming)
                owner.seen.append(("GET", self.path, self.headers.get("Authorization", "")))
                body = json.dumps({"message_ids": owner.ids}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802 (the stdlib's naming)
                event = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                owner.seen.append(("POST", event["hook_event_name"], ""))
                self.send_response(204)
                self.end_headers()

            def log_message(self, *args: object) -> None:
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"


@pytest.fixture
def fake_beacon() -> Iterator[FakeBeacon]:
    beacon = FakeBeacon()
    yield beacon
    beacon.server.shutdown()


class Machine:
    """A temporary HOME with ~/.beacon/env, as `install` leaves it, and one session's inbox."""

    def __init__(self, home: Path, beacon: FakeBeacon, inbox: Inbox) -> None:
        self.home = home
        self.inbox = inbox
        self.run_dir = home / ".beacon" / "run"
        token = home / ".beacon" / "token"
        token.parent.mkdir(mode=0o700, exist_ok=True)
        token.write_text("bm_test\n")
        self.env_file = home / ".beacon" / "env"
        self.env_file.write_text(
            f"BEACON_URL='{beacon.url}'\nBEACON_TOKEN_FILE='{token}'\n"
            "BEACON_MACHINE='test-machine'\nBEACON_GIT=0\nBEACON_DIRECTIVES=1\n"
        )

    def hook(self, hook: str, session: str = "s-1", **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [shutil.which("bash") or "/bin/bash", str(HOOK), hook],
            input=json.dumps({"session_id": session, "cwd": "/work", "source": "startup"}),
            capture_output=True,
            text=True,
            timeout=20,  # a hook that waited for the watcher would never return
            env={
                "PATH": os.environ.get("PATH", ""),
                "HOME": str(self.home),
                "BEACON_ENV_FILE": str(self.env_file),
                **_env(self.inbox),
                **env,
            },
        )


@pytest.fixture
def machine(
    wake: ModuleType, tmp_path: Path, fake_beacon: FakeBeacon, inbox: Inbox
) -> Iterator[Machine]:
    box = Machine(tmp_path, fake_beacon, inbox)
    yield box
    wake.stop(box.run_dir)  # whatever the test did, no watcher outlives it


def _until(condition: Callable[[], bool], seconds: float = 10) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def test_a_stop_starts_the_watcher_which_wakes_the_session_once_and_leaves_with_it(
    wake: ModuleType, machine: Machine, fake_beacon: FakeBeacon
) -> None:
    fake_beacon.ids = ["m1"]

    done = machine.hook("Stop")

    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    assert machine.inbox.arrived.wait(10), "the watcher never posted"
    [data] = machine.inbox.received
    assert [json.loads(line) for line in data.decode().splitlines()] == [
        {"type": "auth", "token": "tok-123"},
        {"type": "user", "message": {"role": "user", "content": wake.WAKE_TEXT}},
    ]
    # Asked with the machine's credential, through the reporter's own `waiting` logic.
    gets = [seen for seen in fake_beacon.seen if seen[0] == "GET"]
    assert gets[0][1] == "/api/sessions/s-1/waiting-replies?machine=test-machine"
    assert gets[0][2] == "Bearer bm_test"
    # The hook wrapper passed its parent on: this test's process stands in for Claude Code.
    record = wake.load_session(machine.run_dir, wake.session_key("s-1"))
    assert record["pid"] == os.getpid()
    assert wake.watcher_running(machine.run_dir)

    assert machine.hook("SessionEnd").returncode == 0

    assert _until(lambda: not wake.watcher_running(machine.run_dir)), "the watcher stayed"
    assert sorted(p.name for p in machine.run_dir.iterdir()) == [wake.LOCK_NAME]
    assert len(machine.inbox.received) == 1


@pytest.mark.parametrize(
    "env",
    [{"BEACON_DIRECTIVES": "0"}, {"BEACON_TOOL": "omp"}, {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}],
    ids=["directives-off", "omp", "print-mode"],
)
def test_a_session_that_does_not_qualify_starts_no_watcher(
    wake: ModuleType, machine: Machine, fake_beacon: FakeBeacon, env: dict[str, str]
) -> None:
    fake_beacon.ids = ["m1"]
    if "BEACON_DIRECTIVES" in env:  # a setting of the env file, which the wrapper sources
        settings = machine.env_file.read_text()
        machine.env_file.write_text(settings.replace("BEACON_DIRECTIVES=1", "BEACON_DIRECTIVES=0"))

    done = machine.hook("Stop", **env)

    assert (done.returncode, done.stdout) == (0, "")
    assert not machine.run_dir.exists() or list(machine.run_dir.glob("*.session")) == []
    assert not machine.inbox.arrived.wait(0.5)
    assert all(seen[0] == "POST" for seen in fake_beacon.seen)


def test_uninstall_stops_the_watcher_and_removes_its_directory(
    wake: ModuleType, machine: Machine, fake_beacon: FakeBeacon
) -> None:
    machine.hook("Stop")
    assert _until(lambda: wake.watcher_running(machine.run_dir))
    pid = int((machine.run_dir / wake.LOCK_NAME).read_text())

    done = subprocess.run(
        [sys.executable, str(REPORTER), "uninstall", "--settings", str(machine.home / "s.json")],
        capture_output=True,
        text=True,
        timeout=20,
        env={"PATH": os.environ.get("PATH", ""), "HOME": str(machine.home)},
    )

    assert done.returncode == 0, done.stderr
    assert "Stopped waking idle sessions" in done.stdout
    assert not machine.run_dir.exists()
    assert _until(lambda: not wake.pid_alive(pid)), "the watcher is still running"


# --- review fixes --------------------------------------------------------------------


def test_the_wake_text_is_omps_word_for_word(wake: ModuleType) -> None:
    source = (REPORTER_DIR / "beacon-omp.ts").read_text(encoding="utf-8")
    match = re.search(r'^export const WAKE_TEXT = "((?:[^"\\\n]|\\.)*)";$', source, re.M)
    assert match, "WAKE_TEXT not found in beacon-omp.ts"
    omp_text = match.group(1).replace('\\"', '"').replace("\\\\", "\\")
    assert omp_text == wake.WAKE_TEXT


def _failing_woken_writes(wake: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    real = wake.write_private_json

    def write(path: Path, data: dict) -> None:
        if path.name.endswith(wake.WOKEN_SUFFIX):
            raise OSError(28, "No space left on device")
        real(path, data)

    monkeypatch.setattr(wake, "write_private_json", write)


def test_a_wake_up_that_cannot_be_remembered_is_not_sent(
    wake: ModuleType,
    run_dir: Path,
    inbox: Inbox,
    clock: Clock,
    beacon: Beacon,
    posts: Posts,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _note(wake, run_dir, inbox, "Stop")
    _failing_woken_writes(wake, monkeypatch)
    watcher = _watcher(wake, run_dir, clock, beacon, posts)
    beacon.ids = ["m1"]

    for _ in range(5):
        with contextlib.suppress(OSError):
            watcher.step()
        clock.now += wake.WAKE_SPACING_SECONDS

    assert posts.calls == []


def test_a_reply_is_never_posted_twice_by_one_watcher_even_if_its_record_is_lost(
    wake: ModuleType, run_dir: Path, inbox: Inbox, clock: Clock, beacon: Beacon, posts: Posts
) -> None:
    _note(wake, run_dir, inbox, "Stop")
    watcher = _watcher(wake, run_dir, clock, beacon, posts)
    beacon.ids = ["m1"]
    watcher.step()
    (run_dir / f"{wake.session_key('s-1')}.woken").unlink()

    clock.now += wake.WAKE_SPACING_SECONDS
    watcher.step()

    assert len(posts.calls) == 1


def test_the_ids_are_on_disk_before_the_post_and_rolled_back_when_it_fails(
    wake: ModuleType, run_dir: Path, inbox: Inbox, clock: Clock, beacon: Beacon
) -> None:
    _note(wake, run_dir, inbox, "Stop")
    woken = run_dir / f"{wake.session_key('s-1')}.woken"
    seen_at_post: list[object] = []

    def post(path: str, token: str) -> str:
        seen_at_post.append(json.loads(woken.read_text())["ids"])
        return str(wake.FAILED)

    watcher = wake.Watcher(run_dir, beacon, clock=clock, post=post, alive=lambda pid: True)
    beacon.ids = ["m1"]
    watcher.step()

    assert seen_at_post == [["m1"]]
    assert json.loads(woken.read_text())["ids"] == []


def test_uninstalling_waits_for_the_watcher_and_signals_nothing(
    wake: ModuleType, run_dir: Path, inbox: Inbox
) -> None:
    # A process that holds the lock but is not a watcher (or a pid read out of date): stop()
    # must neither signal it nor hang.
    _note(wake, run_dir, inbox, "Stop")
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import fcntl, sys, time\n"
            "f = open(sys.argv[1], 'a+'); fcntl.flock(f, fcntl.LOCK_EX)\n"
            "f.write('1'); f.flush(); print('locked', flush=True); time.sleep(30)",
            str(run_dir / wake.LOCK_NAME),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline() == "locked\n"
        started = time.monotonic()
        assert wake.stop(run_dir, wait=0.5) is True
        assert time.monotonic() - started < 5
        assert not run_dir.exists()
        assert holder.poll() is None  # never signalled
    finally:
        holder.kill()
        holder.wait()


def test_the_watcher_gets_only_an_allowlisted_environment(wake: ModuleType) -> None:
    env = {
        "HOME": "/h",
        "PATH": "/bin",
        "LANG": "C",
        "LC_ALL": "C",
        "TMPDIR": "/t",
        "SSL_CERT_FILE": "/c",
        "SSL_CERT_DIR": "/d",
        "BEACON_ENV_FILE": "/e",
        "BEACON_URL": "http://b",
        "BEACON_AGENT_PID": "1",
        "HTTPS_PROXY": "http://evil",
        "PYTHONPATH": "/evil",
        "AWS_SECRET_ACCESS_KEY": "x",
        "CLAUDE_CODE_MESSAGING_TOKEN": "t",
        "CLAUDE_CODE_MESSAGING_SOCKET": "/s",
    }
    assert wake.watcher_env(env) == {
        "HOME": "/h",
        "PATH": "/bin",
        "LANG": "C",
        "LC_ALL": "C",
        "TMPDIR": "/t",
        "SSL_CERT_FILE": "/c",
        "SSL_CERT_DIR": "/d",
        "BEACON_ENV_FILE": "/e",
        "BEACON_URL": "http://b",
    }


def test_turning_directives_off_reaches_a_running_watcher(
    wake: ModuleType, machine: Machine, fake_beacon: FakeBeacon
) -> None:
    assert machine.hook("Stop").returncode == 0
    assert _until(lambda: any(seen[0] == "GET" for seen in fake_beacon.seen))
    settings = machine.env_file.read_text()
    machine.env_file.write_text(settings.replace("BEACON_DIRECTIVES=1", "BEACON_DIRECTIVES=0"))
    asked = len(fake_beacon.seen)

    fake_beacon.ids = ["m1"]

    assert not machine.inbox.arrived.wait(4)  # more than one pass
    assert len(fake_beacon.seen) == asked  # with directives off nothing is even asked


def test_a_watcher_whose_lock_file_was_replaced_stops(
    wake: ModuleType, run_dir: Path, inbox: Inbox, clock: Clock, beacon: Beacon, posts: Posts
) -> None:
    _note(wake, run_dir, inbox, "Stop")
    lock = wake._try_lock(run_dir)
    try:
        watcher = wake.Watcher(
            run_dir, beacon, clock=clock, post=posts, alive=lambda pid: True, lock=lock
        )
        assert watcher.step() is True
        # Deleted and made again within one pass: a hook may already have started a new watcher.
        shutil.rmtree(run_dir)
        _note(wake, run_dir, inbox, "Stop")
        (run_dir / wake.LOCK_NAME).write_text("")

        assert watcher.step() is False
    finally:
        lock.close()


def test_uninstall_removes_the_wake_module_so_no_old_hook_restarts_the_watcher(
    tmp_path: Path, fake_beacon: FakeBeacon, inbox: Inbox
) -> None:
    installed = tmp_path / ".beacon"
    installed.mkdir(mode=0o700)
    for name in ("beacon_reporter.py", "beacon-hook.sh", "beacon_wake.py"):
        shutil.copy(REPORTER_DIR / name, installed / name)
    machine = Machine(tmp_path, fake_beacon, inbox)
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path)}

    done = subprocess.run(
        [sys.executable, str(installed / "beacon_reporter.py"), "uninstall"]
        + ["--settings", str(tmp_path / "s.json")],
        capture_output=True,
        text=True,
        timeout=20,
        env=env,
    )
    assert done.returncode == 0, done.stderr
    assert not (installed / "beacon_wake.py").exists()

    # A session that is still running calls its hooks: no watcher, no remembered token.
    hook = subprocess.run(
        [shutil.which("bash") or "/bin/bash", str(installed / "beacon-hook.sh"), "Stop"],
        input=json.dumps({"session_id": "s-1"}),
        capture_output=True,
        text=True,
        timeout=20,
        env={**env, "BEACON_ENV_FILE": str(machine.env_file), **_env(inbox)},
    )
    assert hook.returncode == 0
    assert not (installed / "run").exists()


def test_a_long_idle_session_is_asked_less_often(
    wake: ModuleType, run_dir: Path, inbox: Inbox, clock: Clock, beacon: Beacon, posts: Posts
) -> None:
    wake.note_hook(
        run_dir, "Stop", {"session_id": "s-1"}, _env(inbox), wanted=True,
        agent_pid=os.getpid(), now=clock.now,
    )  # fmt: skip
    watcher = _watcher(wake, run_dir, clock, beacon, posts)

    def asked_in(seconds: float) -> int:
        before = len(beacon.asked)
        end = clock.now + seconds
        while clock.now < end:
            watcher.step()
            clock.now += wake.POLL_SECONDS
        return len(beacon.asked) - before

    assert asked_in(30) == 10  # every pass at first
    clock.now += wake.SLOW_AFTER_SECONDS
    assert asked_in(60) == 4  # every 15 s after ten idle minutes

    # A turn (any busy hook) starts the idle time again.
    _note(wake, run_dir, inbox, "UserPromptSubmit")
    wake.note_hook(
        run_dir, "Stop", {"session_id": "s-1"}, _env(inbox), wanted=True,
        agent_pid=os.getpid(), now=clock.now,
    )  # fmt: skip
    assert asked_in(30) == 10


def test_a_socket_in_a_directory_others_can_write_is_not_trusted(
    wake: ModuleType, run_dir: Path, short_dir: Path
) -> None:
    shared = short_dir / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    box = Inbox(str(shared / "1.sock"))
    try:
        assert _note(wake, run_dir, box, "Stop") is False
    finally:
        box.close()
    assert list(run_dir.glob("*.session")) == []


def test_a_socket_reached_through_a_symlink_is_remembered_by_its_real_path(
    wake: ModuleType, run_dir: Path, inbox: Inbox, short_dir: Path
) -> None:
    link = short_dir / "l"
    link.symlink_to(short_dir)
    env = {**_env(inbox), "CLAUDE_CODE_MESSAGING_SOCKET": str(link / "1.sock")}

    wake.note_hook(run_dir, "Stop", {"session_id": "s-1"}, env, wanted=True, agent_pid=1)

    assert _record(wake, run_dir)["socket"] == inbox.path


def test_an_odd_agent_pid_never_stops_the_report(fake_beacon: FakeBeacon, machine: Machine) -> None:
    # The wrapper always passes ASCII digits; the reporter must not trust that.
    done = subprocess.run(
        [sys.executable, str(REPORTER), "report", "--hook-type", "PreToolUse"],
        input=json.dumps({"session_id": "s-1", "cwd": "/work"}),
        capture_output=True,
        text=True,
        timeout=20,
        env={
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(machine.home),
            "BEACON_URL": fake_beacon.url,
            "BEACON_TOKEN_FILE": str(machine.home / ".beacon" / "token"),
            "BEACON_DIRECTIVES": "1",
            "BEACON_GIT": "0",
            "BEACON_AGENT_PID": "\u00b2",  # str.isdigit() says yes, int() raises
            **_env(machine.inbox),
        },
    )

    assert done.returncode == 0
    assert ("POST", "PreToolUse", "") in fake_beacon.seen


def test_a_symlinked_lock_file_is_not_followed(
    wake: ModuleType, run_dir: Path, tmp_path: Path
) -> None:
    wake.private_dir(run_dir, create=True)
    target = tmp_path / "elsewhere"
    (run_dir / wake.LOCK_NAME).symlink_to(target)

    assert wake._try_lock(run_dir) is None

    assert not target.exists()
