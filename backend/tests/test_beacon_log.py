"""beacon-log, the ledger CLI shipped with the reporter (stdlib, Python 3.9).

Loaded from its file like the reporter; the end-to-end tests route its HTTP
calls into the app through TestClient instead of a network socket.
"""

import argparse
import ast
import importlib.util
import io
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from fastapi.testclient import TestClient

from beacon.config import Settings
from beacon.ledger.schema import ULID
from tests.board_helpers import fetch
from tests.ledger_helpers import REMOTE, world

REPORTER_DIR = Path(__file__).resolve().parents[2] / "reporter"
CLI = REPORTER_DIR / "beacon_log.py"


@pytest.fixture(scope="module")
def cli() -> ModuleType:
    spec = importlib.util.spec_from_file_location("beacon_log", CLI)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_it_parses_as_python_3_9() -> None:
    ast.parse(CLI.read_text(), feature_version=(3, 9))


def test_ulids_match_the_server(cli: ModuleType) -> None:
    first, second = cli.new_ulid(1_700_000_000), cli.new_ulid(1_700_000_001)
    assert ULID.match(first) and ULID.match(second)
    assert first < second  # sortable by time


ANSWER = """Here is my analysis.

```beacon-ledger
[{"type": "finding", "summary": "draft"}]
```

On reflection:

```beacon-ledger
[
  {"type": "finding", "summary": "The cache key\\nignores the locale", "confidence": "high"},
  {"type": "decision", "subject": "db/pool", "summary": "Pool size 8", "body": "Benchmarked."}
]
```
"""


def test_the_last_block_wins(cli: ModuleType) -> None:
    entries = cli.parse_model_output(ANSWER)
    assert entries == [
        {"type": "finding", "summary": "The cache key ignores the locale", "confidence": "high"},
        {
            "type": "decision",
            "subject": "db/pool",
            "summary": "Pool size 8",
            "body": [{"kind": "text", "text": "Benchmarked."}],
        },
    ]


@pytest.mark.parametrize(
    "block",
    [
        "not json",
        '{"type": "finding", "summary": "an object, not a list"}',
        '[{"type": "checkpoint", "summary": "not a client type"}]',
        '[{"type": "decision", "summary": "no subject"}]',
        '[{"type": "finding", "summary": "' + "x" * 201 + '"}]',
        '[{"type": "finding", "summary": "ok"}, {"type": "finding"}]',
        "[" + ",".join(['{"type": "finding", "summary": "x"}'] * 21) + "]",
    ],
)
def test_a_malformed_block_is_dropped_whole(
    cli: ModuleType, block: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.parse_model_output(f"```beacon-ledger\n{block}\n```") == []
    assert "dropped" in capsys.readouterr().err


def test_no_block_is_nothing(cli: ModuleType) -> None:
    assert cli.parse_model_output("just prose") == []


class AppClient:
    """beacon_log.Client's interface, answered by the app in-process."""

    def __init__(self, client: TestClient, token: str) -> None:
        self.client = client
        self.token = token

    def call(
        self, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None
    ) -> tuple[int, bytes, dict[str, str]]:
        all_headers = {"Authorization": f"Bearer {self.token}", **(headers or {})}
        response = self.client.request(method, path, json=body, headers=all_headers)
        return response.status_code, response.content, dict(response.headers)


def test_append_tail_and_digest_end_to_end(
    cli: ModuleType,
    client: TestClient,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Run inside omp, the shell names a session: the "missing session" check below needs none.
    monkeypatch.delenv("BEACON_SESSION_ID", raising=False)
    monkeypatch.delenv("PI_SESSION_ID", raising=False)
    app = AppClient(client, world(client))
    assert (
        cli.main(["append", "finding", "The cache key ignores the locale", "--session", "s-1"], app)
        == 0
    )
    assert capsys.readouterr().out.startswith("#1 ")
    code = cli.main(
        ["append", "decision", "Pool size 8", "--subject", "db/pool", "--session", "s-1"], app
    )
    assert code == 0
    capsys.readouterr()

    assert cli.main(["tail", "--session", "s-1"], app) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == [
        "#1 finding [mac-mini] The cache key ignores the locale",
        "#2 decision/proposed [mac-mini] db/pool: Pool size 8",
    ]

    assert cli.main(["digest", "--session", "s-1"], app) == 0
    captured = capsys.readouterr()
    assert captured.out.startswith("Beacon ledger · project demo · as of seq 2")
    assert "beacon-session-id: s-1" in captured.err

    # Failing loudly: a secret, a missing session, a bad type.
    assert cli.main(["append", "finding", "key ghp_" + "a1" * 20, "--session", "s-1"], app) == 1
    assert "github-token" in capsys.readouterr().err
    assert cli.main(["append", "finding", "x"], app) == 1
    assert "no session id" in capsys.readouterr().err
    assert cli.main(["append", "nonsense", "x", "--session", "s-1"], app) == 1


def test_session_id_comes_from_the_flag_then_beacon_then_omp(cli: ModuleType) -> None:
    def session(flag: str | None, env: dict[str, str]) -> str:
        return cli.require_session(argparse.Namespace(session=flag), env)

    # omp's bash tool sets PI_SESSION_ID: enough on its own.
    assert session(None, {"PI_SESSION_ID": "omp-1"}) == "omp-1"
    # Anything naming the session on purpose wins over it.
    assert session(None, {"BEACON_SESSION_ID": "b-1", "PI_SESSION_ID": "omp-1"}) == "b-1"
    assert session("s-1", {"BEACON_SESSION_ID": "b-1", "PI_SESSION_ID": "omp-1"}) == "s-1"
    # Empty values count as unset.
    assert session(None, {"BEACON_SESSION_ID": "", "PI_SESSION_ID": "omp-1"}) == "omp-1"
    with pytest.raises(cli.CliError, match="no session id"):
        session(None, {"PI_SESSION_ID": ""})


def test_the_wrapper_contract(
    cli: ModuleType,
    client: TestClient,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    app = AppClient(client, world(client, audience="lan"))  # this machine runs the local model
    client.post(
        "/api/ledger/entries",
        json={
            "id": cli.new_ulid(),
            "type": "finding",
            "summary": "LAN detail",
            "visibility": "lan-only",
        },
        headers={"Authorization": f"Bearer {app.token}", "X-Beacon-Session": "s-1"},
    )
    # 1. A local model's wrapper starts a session in the repo and reads the
    #    LAN digest. The session gets its project from the git remote.
    monkeypatch.setattr(cli.reporter, "git_info", lambda cwd, hook: {"git_remote": REMOTE})
    monkeypatch.setattr(cli.reporter, "MACHINE", "mac-mini")  # ~/.beacon/env sets it
    monkeypatch.chdir(tmp_path)
    assert (
        cli.main(["digest", "--tool", "local-llm", "--start-session", "--audience", "lan"], app)
        == 0
    )
    captured = capsys.readouterr()
    session = captured.err.split("beacon-session-id: ")[1].strip()
    assert "LAN detail" in captured.out and "audience lan" in captured.out
    assert fetch(settings, "SELECT tool FROM sessions WHERE session_id = :s", s=session) == [
        ("local-llm",)
    ]

    # 3. The model's answer goes through stdin; the last block is appended.
    monkeypatch.setattr(sys, "stdin", io.StringIO(ANSWER))
    assert cli.main(["append", "--from-model-output", "-", "--session", session], app) == 0
    rows = fetch(
        settings,
        "SELECT type, status, agent FROM ledger WHERE session_id = :s ORDER BY seq",
        s=session,
    )
    assert [tuple(r) for r in rows] == [
        ("finding", None, "local-llm"),
        ("decision", "proposed", "local-llm"),
    ]

    # A malformed block appends nothing and does not fail the wrapper.
    monkeypatch.setattr(sys, "stdin", io.StringIO("```beacon-ledger\n{oops\n```"))
    assert cli.main(["append", "--from-model-output", "-", "--session", session], app) == 0
    assert len(fetch(settings, "SELECT 1 FROM ledger WHERE session_id = :s", s=session)) == 2
    assert json.loads(json.dumps(rows[0][0])) == "finding"


def test_install_serves_the_cli(client: TestClient) -> None:
    script = client.get("/install.sh").text
    assert "/reporter/beacon_log.py" in script and "/reporter/beacon-log.sh" in script
    assert client.get("/reporter/beacon_log.py").status_code == 200
    assert client.get("/reporter/beacon-log.sh").status_code == 200
