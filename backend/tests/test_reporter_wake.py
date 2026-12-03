"""beacon_wake.py: waking an idle Claude Code session when an operator's reply waits for it.

Like the reporter, it is a standalone script, so it is loaded from its file. Unit tests drive the
hook side and the watcher with an injected clock, Beacon answer and socket post; the end-to-end
tests run the real hook wrapper, which starts the real watcher against a fake Beacon and a fake
Claude Code inbox (a Unix socket that records what it receives).
"""

import importlib.util
import json
import os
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
    # A socket path must stay under ~104 bytes; pytest's tmp_path on macOS does not.
    path = Path(tempfile.mkdtemp(prefix="bw", dir="/tmp"))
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

    closed = Inbox(str(short_dir / "closed.sock"))
    closed.close()  # the file stays, nobody listens: a crashed session
    assert wake.post_wake(closed.path, "t") == wake.GONE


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
        token.parent.mkdir(mode=0o700)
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
