"""`install --omp` and `uninstall`: the omp extension and Beacon's MCP server for omp.

The real installer script runs against a fake Beacon in a temporary HOME; nothing here touches the
developer's own ~/.omp, ~/.claude or ~/.beacon. The extension file is a stand-in: the installer
copies bytes and never looks inside.
"""

import http.server
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

import pytest

from beacon.api.install import INSTALL_SCRIPT, REPORTER_FILES

REPORTER_DIR = Path(__file__).resolve().parents[2] / "reporter"
REPORTER = REPORTER_DIR / "beacon_reporter.py"
EXTENSION = "beacon-omp.ts"
TOKEN = "bm_secret_token_value"
EXTENSION_V1 = "// stand-in extension, v1\nexport default function () {}\n"
EXTENSION_V2 = "// stand-in extension, v2\nexport default function () {}\n"


@pytest.fixture(scope="module")
def reporter() -> ModuleType:
    spec = importlib.util.spec_from_file_location("beacon_reporter_omp", REPORTER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakeBeacon(http.server.BaseHTTPRequestHandler):
    """Enrolls and verifies a machine, and serves the reporter files from ``server.files``."""

    def _send(self, status: int, body: bytes, content_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802 (the stdlib's naming)
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.enrollments.append(body)  # type: ignore[attr-defined]
        self._send(200, json.dumps({"token": TOKEN}).encode())

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/machine":
            machine = self.server.enrollments[-1]["machine"]  # type: ignore[attr-defined]
            self._send(200, json.dumps({"machine": machine}).encode())
            return
        name = self.path.removeprefix("/reporter/")
        path = self.server.files / name  # type: ignore[attr-defined]
        if self.path.startswith("/reporter/") and path.is_file():
            self._send(200, path.read_bytes(), "application/octet-stream")
        else:
            self._send(404, b'{"detail":"no such reporter file"}')

    def log_message(self, *args: object) -> None:
        pass


@dataclass
class Machine:
    """A temporary HOME and a download directory, served by a fake Beacon."""

    server: http.server.HTTPServer
    home: Path
    download: Path

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"

    @property
    def beacon(self) -> Path:
        return self.home / ".beacon"

    @property
    def omp(self) -> Path:
        """The agent directory the tests pass with ``--omp-dir``."""
        return self.home / "omp-agent"

    def set_extension(self, text: str | None) -> None:
        path = self.download / EXTENSION
        if text is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(text)

    def env(self, **extra: str) -> dict[str, str]:
        return {"PATH": os.environ.get("PATH", ""), "HOME": str(self.home), **extra}

    def run(self, command: str, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        argv = [sys.executable, str(self.download / "beacon_reporter.py"), command]
        if command == "install":
            argv += ["--beacon-url", self.url, "--enroll-token", "be_one_time"]
            argv += ["--machine", "test-machine"]
        return subprocess.run(
            [*argv, *args], capture_output=True, text=True, timeout=30, env=self.env(**env)
        )

    def install(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        return self.run("install", "--omp-dir", str(self.omp), *args, **env)

    def backups(self, directory: Path) -> list[Path]:
        return sorted(directory.glob("*.beacon-backup-*"))


@pytest.fixture
def machine(tmp_path: Path) -> Iterator[Machine]:
    download = tmp_path / "download"
    download.mkdir()
    for name in ("beacon_reporter.py", "beacon-hook.sh"):
        shutil.copy(REPORTER_DIR / name, download / name)
    (download / EXTENSION).write_text(EXTENSION_V1)
    home = tmp_path / "home"
    home.mkdir()
    server = http.server.HTTPServer(("127.0.0.1", 0), _FakeBeacon)
    server.enrollments = []  # type: ignore[attr-defined]
    server.files = download  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield Machine(server, home, download)
    server.shutdown()


def _mcp(machine: Machine) -> dict:
    return json.loads((machine.omp / "mcp.json").read_text())


def _extension(machine: Machine) -> Path:
    return machine.omp / "extensions" / "beacon.ts"


# --- without --omp, omp is not touched -----------------------------------------


def test_an_install_without_omp_leaves_omp_alone(machine: Machine) -> None:
    done = machine.run("install")

    assert done.returncode == 0, done.stderr
    assert not (machine.home / ".omp").exists()
    assert not (machine.beacon / EXTENSION).exists()


def test_an_install_without_omp_needs_no_extension_file(machine: Machine) -> None:
    machine.set_extension(None)  # a server older than omp support does not offer it

    done = machine.run("install")

    assert done.returncode == 0, done.stderr
    assert (machine.beacon / "token").is_file()


# --- install --omp -------------------------------------------------------------


def test_install_puts_the_extension_and_the_mcp_server_in_the_agent_directory(
    machine: Machine,
) -> None:
    done = machine.install("--omp")

    assert done.returncode == 0, done.stderr
    assert (machine.beacon / EXTENSION).read_text() == EXTENSION_V1
    assert _extension(machine).read_text() == EXTENSION_V1
    assert _extension(machine).stat().st_mode & 0o777 == 0o644
    servers = _mcp(machine)["mcpServers"]
    assert list(servers) == ["beacon"]
    assert servers["beacon"]["type"] == "http"
    assert servers["beacon"]["url"] == f"{machine.url}/mcp"
    assert servers["beacon"]["headers"]["Authorization"].startswith("!")


def test_no_secret_is_recorded_in_omp_s_files_or_the_output(machine: Machine) -> None:
    done = machine.install("--omp")

    assert done.returncode == 0, done.stderr
    assert TOKEN not in (machine.omp / "mcp.json").read_text()
    assert TOKEN not in _extension(machine).read_text()
    assert TOKEN not in done.stdout + done.stderr
    assert (machine.beacon / "token").read_text().strip() == TOKEN


def test_the_installed_hook_reports_with_only_the_environment_the_omp_extension_passes(
    machine: Machine,
) -> None:
    """The extension hands the hook HOME, PATH (and a few more) plus BEACON_TOOL, never omp's whole
    environment: everything else the reporter needs must be in the env file next to the hook."""
    done = machine.install("--omp", BEACON_TLS_ALLOW_LEGACY_CA="1")
    assert done.returncode == 0, done.stderr
    written = (machine.beacon / "env").read_text()
    payload = {"session_id": "omp-session", "cwd": str(machine.home), "hook_event_name": "Stop"}

    report = subprocess.run(
        [str(machine.beacon / "beacon-hook.sh"), "Stop"],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=30,
        env={"HOME": str(machine.home), "PATH": os.environ.get("PATH", ""), "BEACON_TOOL": "omp"},
    )

    assert report.returncode == 0, report.stderr
    for key in ("BEACON_URL", "BEACON_MACHINE", "BEACON_TOKEN_FILE", "BEACON_TLS_ALLOW_LEGACY_CA"):
        assert f"{key}=" in written
    event = machine.server.enrollments[-1]  # type: ignore[attr-defined]
    assert (event["session_id"], event["tool"], event["machine"]) == (
        "omp-session",
        "omp",
        "test-machine",
    )


def test_a_new_mcp_file_is_private(machine: Machine) -> None:
    machine.install("--omp")

    assert (machine.omp / "mcp.json").stat().st_mode & 0o777 == 0o600


def test_installing_again_changes_nothing_and_adds_no_duplicate(machine: Machine) -> None:
    machine.install("--omp")
    first = (machine.omp / "mcp.json").read_bytes()

    done = machine.install("--omp")

    assert done.returncode == 0, done.stderr
    assert (machine.omp / "mcp.json").read_bytes() == first
    assert list(_mcp(machine)["mcpServers"]) == ["beacon"]
    assert _extension(machine).read_text() == EXTENSION_V1
    assert machine.backups(machine.omp) == []
    assert machine.backups(machine.omp / "extensions") == []


def test_a_new_extension_replaces_the_old_copy_without_a_backup(machine: Machine) -> None:
    machine.install("--omp")
    machine.set_extension(EXTENSION_V2)

    done = machine.install("--omp")

    assert done.returncode == 0, done.stderr
    assert _extension(machine).read_text() == EXTENSION_V2
    assert (machine.beacon / EXTENSION).read_text() == EXTENSION_V2
    assert machine.backups(machine.omp / "extensions") == []


def test_an_extension_somebody_edited_is_kept_beside_the_new_one(machine: Machine) -> None:
    machine.install("--omp")
    _extension(machine).write_text("// my own edit\n")
    machine.set_extension(EXTENSION_V2)

    machine.install("--omp")

    assert _extension(machine).read_text() == EXTENSION_V2
    kept = machine.backups(machine.omp / "extensions")
    assert [path.read_text() for path in kept] == ["// my own edit\n"]
    # omp loads *.ts and *.js from that directory; a backup must not be one of them.
    assert all(path.suffix not in (".ts", ".js") for path in kept)


MY_MCP = """{
\t"$schema": "https://example.invalid/mcp-schema.json",
\t"mcpServers": {
\t\t"files": {
\t\t\t"command": "npx",
\t\t\t"args": ["-y", "some-server"]
\t\t}
\t},
\t"disabledServers": ["old"]
}
"""


def test_the_entry_is_merged_into_an_existing_file_without_touching_the_rest(
    machine: Machine,
) -> None:
    machine.omp.mkdir()
    mcp = machine.omp / "mcp.json"
    mcp.write_text(MY_MCP)
    mcp.chmod(0o644)

    done = machine.install("--omp")

    assert done.returncode == 0, done.stderr
    merged = json.loads(mcp.read_text())
    before = json.loads(MY_MCP)
    assert merged["mcpServers"]["files"] == before["mcpServers"]["files"]
    assert {k: v for k, v in merged.items() if k != "mcpServers"} == {
        k: v for k, v in before.items() if k != "mcpServers"
    }
    assert list(merged["mcpServers"]) == ["files", "beacon"]
    assert mcp.stat().st_mode & 0o777 == 0o644  # the user's own mode is kept
    assert mcp.read_text().startswith('{\n\t"$schema"')  # and so is their indentation


def test_the_existing_file_is_backed_up_before_it_changes(machine: Machine) -> None:
    machine.omp.mkdir()
    (machine.omp / "mcp.json").write_text(MY_MCP)

    done = machine.install("--omp")

    assert done.returncode == 0, done.stderr
    assert [path.read_text() for path in machine.backups(machine.omp)] == [MY_MCP]


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("{ not json", id="malformed"),
        pytest.param('{"mcpServers": {"files": {}},}', id="trailing-comma"),
        pytest.param("[1, 2]", id="not-an-object"),
        pytest.param('{"mcpServers": ["beacon"]}', id="servers-not-an-object"),
        pytest.param(
            '{"mcpServers": {"beacon": {"type": "stdio", "command": "mine"}}}', id="foreign-beacon"
        ),
        pytest.param(
            '{"mcpServers": {"beacon": {"type": "http", "url": "https://other.invalid/mcp", '
            '"headers": {"Authorization": "Bearer their-own"}}}}',
            id="foreign-beacon-same-shape",
        ),
    ],
)
def test_a_file_that_cannot_be_merged_safely_is_refused_and_nothing_changes(
    machine: Machine, content: str
) -> None:
    machine.omp.mkdir()
    mcp = machine.omp / "mcp.json"
    mcp.write_text(content)

    done = machine.install("--omp")

    assert done.returncode == 1
    assert "mcp.json" in done.stderr
    assert mcp.read_text() == content
    assert machine.backups(machine.omp) == []
    # Refused before anything else happened: the single-use token was not spent, nothing is
    # installed, and no extension was copied.
    assert machine.server.enrollments == []  # type: ignore[attr-defined]
    assert not machine.beacon.exists()
    assert not (machine.omp / "extensions").exists()


def test_omp_from_a_server_without_the_extension_is_refused_before_anything_changes(
    machine: Machine,
) -> None:
    machine.set_extension(None)

    done = machine.install("--omp")

    assert done.returncode == 1
    assert EXTENSION in done.stderr
    assert machine.server.enrollments == []  # type: ignore[attr-defined]
    assert not machine.beacon.exists()
    assert not machine.omp.exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
@pytest.mark.parametrize(
    "case", ["agent-dir-read-only", "extensions-read-only", "extensions-a-file"]
)
def test_an_omp_directory_that_cannot_be_written_is_refused_before_anything_changes(
    machine: Machine, case: str
) -> None:
    machine.omp.mkdir()
    extensions = machine.omp / "extensions"
    locked = None
    if case == "extensions-a-file":
        extensions.write_text("not a directory")
    else:
        locked = machine.omp
        if case == "extensions-read-only":
            extensions.mkdir()
            locked = extensions
        locked.chmod(0o555)
    try:
        done = machine.install("--omp")
    finally:
        if locked is not None:
            locked.chmod(0o755)

    assert done.returncode == 1
    assert str(machine.omp) in done.stderr
    assert machine.server.enrollments == []  # type: ignore[attr-defined]
    assert not machine.beacon.exists()


def test_omp_with_another_target_directory_is_refused_before_anything_changes(
    machine: Machine,
) -> None:
    # The extension always runs ~/.beacon/beacon-hook.sh: installed elsewhere, omp would report
    # nothing while the install said it would.
    elsewhere = machine.home / "elsewhere"

    done = machine.install("--target-dir", str(elsewhere), "--omp")

    assert done.returncode == 1
    assert "--target-dir" in done.stderr
    assert machine.server.enrollments == []  # type: ignore[attr-defined]
    assert not elsewhere.exists()
    assert not machine.omp.exists()


def test_the_default_target_directory_spelled_out_is_accepted_with_omp(machine: Machine) -> None:
    done = machine.install("--target-dir", f"{machine.home}/./.beacon/", "--omp")

    assert done.returncode == 0, done.stderr
    assert _extension(machine).read_text() == EXTENSION_V1


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_an_extension_that_could_not_be_replaced_is_still_recognised_by_uninstall(
    reporter: ModuleType, tmp_path: Path
) -> None:
    download = tmp_path / "download"
    download.mkdir()
    (download / EXTENSION).write_text(EXTENSION_V2)
    kept = tmp_path / "beacon"
    kept.mkdir()
    (kept / EXTENSION).write_text(EXTENSION_V1)
    extensions = tmp_path / "omp" / "extensions"
    extensions.mkdir(parents=True)
    (extensions / "beacon.ts").write_text(EXTENSION_V1)

    extensions.chmod(0o555)  # the update of the installed copy fails
    try:
        with pytest.raises(PermissionError):
            reporter.install_omp(download, kept, tmp_path / "omp", "https://beacon.example")
    finally:
        extensions.chmod(0o755)
    reporter.uninstall_omp(kept, tmp_path / "omp")

    assert not (extensions / "beacon.ts").exists()


# --- the header command ---------------------------------------------------------


def _header_command(reporter: ModuleType, token_file: Path) -> str:
    value = reporter.omp_mcp_entry("https://beacon.example", token_file)["headers"]["Authorization"]
    assert value.startswith("!")
    return str(value[1:])


@pytest.mark.parametrize(
    "directory",
    ["plain", "with space", "it's quoted", "dollar$HOME `x`", "new\nline", "ünïcode ✓"],
)
def test_the_header_command_prints_exactly_the_bearer_header(
    reporter: ModuleType, tmp_path: Path, directory: str
) -> None:
    token_file = tmp_path / directory / "token"
    token_file.parent.mkdir()
    token_file.write_text(TOKEN + "\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    done = subprocess.run(
        ["sh", "-c", _header_command(reporter, token_file)],
        capture_output=True,
        text=True,
        cwd=elsewhere,
        env={"PATH": os.environ.get("PATH", "")},
    )

    assert done.returncode == 0
    assert done.stdout == f"Bearer {TOKEN}"
    assert done.stderr == ""


@pytest.mark.parametrize("content", [None, "", "\n"], ids=["missing", "empty", "blank"])
def test_the_header_command_fails_without_a_token_so_omp_sends_no_header(
    reporter: ModuleType, tmp_path: Path, content: str | None
) -> None:
    token_file = tmp_path / "token"
    if content is not None:
        token_file.write_text(content)

    done = subprocess.run(
        ["sh", "-c", _header_command(reporter, token_file)],
        capture_output=True,
        text=True,
        env={"PATH": os.environ.get("PATH", "")},
    )

    assert done.returncode != 0
    assert done.stdout == ""


def test_the_installed_header_command_prints_the_installed_token(machine: Machine) -> None:
    machine.install("--omp")
    command = _mcp(machine)["mcpServers"]["beacon"]["headers"]["Authorization"][1:]

    done = subprocess.run(
        ["sh", "-c", command],
        capture_output=True,
        text=True,
        cwd="/",
        env={"PATH": os.environ.get("PATH", "")},
    )

    assert done.stdout == f"Bearer {TOKEN}"


# --- uninstall ------------------------------------------------------------------


def test_uninstall_removes_what_install_added_and_nothing_else(machine: Machine) -> None:
    machine.omp.mkdir()
    (machine.omp / "mcp.json").write_text(MY_MCP)
    machine.install("--omp")

    done = machine.run("uninstall", "--omp-dir", str(machine.omp))

    assert done.returncode == 0, done.stderr
    assert not _extension(machine).exists()
    assert _mcp(machine) == json.loads(MY_MCP)


def test_uninstall_leaves_an_extension_and_a_server_that_were_changed(machine: Machine) -> None:
    machine.install("--omp")
    _extension(machine).write_text("// my own version\n")
    mcp = _mcp(machine)
    mcp["mcpServers"]["beacon"]["timeout"] = 5000  # an edit makes the entry theirs
    mcp["mcpServers"]["files"] = {"command": "npx"}
    (machine.omp / "mcp.json").write_text(json.dumps(mcp))
    before = (machine.omp / "mcp.json").read_text()

    done = machine.run("uninstall", "--omp-dir", str(machine.omp))

    assert done.returncode == 0, done.stderr
    assert _extension(machine).read_text() == "// my own version\n"
    assert (machine.omp / "mcp.json").read_text() == before


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param({"type": "http", "url": "https://other.invalid/mcp"}, id="other-keys"),
        # The same three keys as ours, but not this machine's header command.
        pytest.param(
            {
                "type": "http",
                "url": "https://other.invalid/mcp",
                "headers": {"Authorization": "!printf 'Bearer %s' \"$THEIR_TOKEN\""},
            },
            id="same-shape",
        ),
    ],
)
def test_uninstall_leaves_a_foreign_server_of_the_same_name(machine: Machine, entry: dict) -> None:
    machine.omp.mkdir()
    foreign = json.dumps({"mcpServers": {"beacon": entry}})
    (machine.omp / "mcp.json").write_text(foreign)

    done = machine.run("uninstall", "--omp-dir", str(machine.omp))

    assert done.returncode == 0, done.stderr
    assert (machine.omp / "mcp.json").read_text() == foreign
    assert machine.backups(machine.omp) == []


def test_uninstall_on_a_machine_that_never_used_omp_does_nothing_to_omp(machine: Machine) -> None:
    machine.run("install")

    done = machine.run("uninstall")

    assert done.returncode == 0, done.stderr
    assert not (machine.home / ".omp").exists()


def test_a_broken_mcp_file_does_not_stop_the_rest_of_the_uninstall(machine: Machine) -> None:
    machine.run("install")
    machine.omp.mkdir()
    (machine.omp / "mcp.json").write_text("{ not json")

    done = machine.run("uninstall", "--omp-dir", str(machine.omp))

    assert done.returncode == 0, done.stderr
    assert (machine.omp / "mcp.json").read_text() == "{ not json"


# --- where omp's agent directory is ------------------------------------------------


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        pytest.param({}, "home/.omp/agent", id="default"),
        pytest.param({"PI_CODING_AGENT_DIR": "~/elsewhere"}, "home/elsewhere", id="agent-dir"),
        pytest.param({"PI_CONFIG_DIR": ".omp-work"}, "home/.omp-work/agent", id="config-dir"),
        # omp joins PI_CONFIG_DIR to the home directory even when it is absolute.
        pytest.param({"PI_CONFIG_DIR": "/abs/.o"}, "home/abs/.o/agent", id="absolute-config-dir"),
        pytest.param({"OMP_PROFILE": "work"}, "home/.omp/profiles/work/agent", id="profile"),
        pytest.param(
            {"OMP_PROFILE": " w-2.x_y "}, "home/.omp/profiles/w-2.x_y/agent", id="trimmed"
        ),
        pytest.param({"PI_PROFILE": "work"}, "home/.omp/profiles/work/agent", id="legacy-profile"),
        pytest.param(
            {"OMP_PROFILE": "work", "PI_PROFILE": "other"},
            "home/.omp/profiles/work/agent",
            id="omp-profile-wins",
        ),
        pytest.param(
            {"OMP_PROFILE": "", "PI_PROFILE": "other"}, "home/.omp/agent", id="empty-profile-wins"
        ),
        pytest.param({"OMP_PROFILE": "default"}, "home/.omp/agent", id="default-profile-named"),
        pytest.param(
            {"OMP_PROFILE": "work", "PI_CODING_AGENT_DIR": "/ignored"},
            "home/.omp/profiles/work/agent",
            id="a-profile-ignores-the-agent-dir",
        ),
        pytest.param(
            {"PI_CONFIG_DIR": ".o", "OMP_PROFILE": "w"}, "home/.o/profiles/w/agent", id="both"
        ),
    ],
)
def test_the_agent_directory_follows_omp_s_own_rules(
    reporter: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, env: dict, expected: str
) -> None:
    monkeypatch.setattr(reporter, "HOME", tmp_path / "home")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # for ~ in the values

    assert reporter.omp_agent_dir(None, env) == tmp_path / expected


def test_an_explicit_directory_wins_over_the_environment(
    reporter: ModuleType, tmp_path: Path
) -> None:
    where = reporter.omp_agent_dir(str(tmp_path / "mine"), {"OMP_PROFILE": "work"})

    assert where == tmp_path / "mine"


# Everything omp itself refuses ("Invalid OMP profile"), which includes every name that is not a
# single path component.
@pytest.mark.parametrize(
    "name", ["..", "a/b", "a\\b", ".", "Work", "a.", "-a", "a b", "nul", "com1.txt", "a" * 65]
)
def test_a_profile_name_omp_refuses_is_refused(reporter: ModuleType, name: str) -> None:
    with pytest.raises(reporter.InstallError):
        reporter.omp_agent_dir(None, {"OMP_PROFILE": name})


def test_install_follows_the_environment_when_no_directory_is_given(machine: Machine) -> None:
    done = machine.run("install", "--omp", OMP_PROFILE="work")

    assert done.returncode == 0, done.stderr
    agent = machine.home / ".omp" / "profiles" / "work" / "agent"
    assert (agent / "extensions" / "beacon.ts").is_file()
    assert "beacon" in json.loads((agent / "mcp.json").read_text())["mcpServers"]


# --- the served install script ------------------------------------------------------


def test_the_extension_is_one_of_the_files_beacon_serves() -> None:
    assert REPORTER_FILES[EXTENSION]
    assert f"/reporter/{EXTENSION}" in INSTALL_SCRIPT


@pytest.mark.skipif(shutil.which("curl") is None, reason="the install script needs curl")
@pytest.mark.parametrize("served", [True, False], ids=["served", "an-older-server"])
def test_the_install_script_works_with_and_without_the_extension_on_the_server(
    machine: Machine, served: bool
) -> None:
    for name in ("beacon_wake.py", "beacon_log.py", "beacon-log.sh"):
        shutil.copy(REPORTER_DIR / name, machine.download / name)
    machine.set_extension(EXTENSION_V1 if served else None)
    script = machine.download / "install.sh"
    script.write_text(INSTALL_SCRIPT.format(url=machine.url))

    plain = subprocess.run(
        ["sh", str(script), "be_one_time", "--machine", "test-machine"],
        capture_output=True,
        text=True,
        timeout=60,
        env=machine.env(),
    )
    with_omp = subprocess.run(
        ["sh", str(script), "be_one_time", "--machine", "test-machine", "--omp"]
        + ["--omp-dir", str(machine.omp)],
        capture_output=True,
        text=True,
        timeout=60,
        env=machine.env(),
    )

    assert plain.returncode == 0, plain.stderr  # a server without the file never breaks the install
    if served:
        assert with_omp.returncode == 0, with_omp.stderr
        assert _extension(machine).read_text() == EXTENSION_V1
    else:
        assert with_omp.returncode == 1
        assert EXTENSION in with_omp.stderr
        assert not machine.omp.exists()
