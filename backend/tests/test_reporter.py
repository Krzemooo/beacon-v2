"""The reporter is a standalone script (it cannot import Beacon), so these
tests load it from its file and check it against the backend."""

import importlib.util
import json
import subprocess
import time
from pathlib import Path
from types import ModuleType

import pytest

from beacon.api.events import IngestEvent
from beacon.ingest.hmac_tokens import mint_token, verify_token

REPORTER = Path(__file__).resolve().parents[2] / "reporter" / "beacon_reporter.py"


@pytest.fixture(scope="module")
def reporter() -> ModuleType:
    spec = importlib.util.spec_from_file_location("beacon_reporter", REPORTER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_reporter_and_backend_mint_identical_tokens(reporter: ModuleType) -> None:
    from_reporter = reporter.mint_ingest_token("studio", "s-1", "secret", now=1_700_000_000)
    assert from_reporter == mint_token("studio", "s-1", 1_700_000_300, "secret")
    assert verify_token(from_reporter, "secret", now=1_700_000_000).session_id == "s-1"


def test_reporter_knows_every_hook_the_backend_maps(reporter: ModuleType) -> None:
    from beacon.domain.status import HOOK_STATUS

    assert {hook: s.value for hook, s in HOOK_STATUS.items()} == reporter.HOOK_STATUS


@pytest.mark.parametrize("hook", ["PreToolUse", "PermissionRequest", "Notification", "Stop"])
def test_built_events_are_valid_ingest_bodies(reporter: ModuleType, hook: str) -> None:
    payload = {
        "session_id": "s-1",
        "cwd": "/home/dev/beacon",
        "tool_name": "Bash",
        "tool_input": {"command": "uv run pytest"},
        "message": "Claude needs your permission",
        "last_assistant_message": "Done.",
    }
    event = reporter.build_event(hook, payload)
    parsed = IngestEvent.model_validate(event)
    assert parsed.project == "beacon"
    assert parsed.hook_event_name == hook


def test_transcript_tail_keeps_only_prose(reporter: ModuleType, tmp_path: Path) -> None:
    lines = [
        {"type": "user", "message": {"role": "user", "content": "fix the tests"}},
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "tool_use", "name": "Bash"}]},
        },
        {"type": "attachment"},
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "All green."}]},
        },
    ]
    path = tmp_path / "t.jsonl"
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\nnot json\n")
    assert reporter.read_transcript(str(path)) == [
        {"role": "user", "text": "fix the tests"},
        {"role": "assistant", "text": "All green."},
    ]
    assert reporter.read_transcript(str(tmp_path / "missing")) is None


def test_install_then_uninstall_leaves_settings_unchanged(
    reporter: ModuleType, tmp_path: Path
) -> None:
    hook = tmp_path / ".beacon" / "beacon-hook.sh"
    original = {
        "model": "opus",
        "hooks": {"Stop": [{"matcher": "", "hooks": [{"type": "command", "command": "notify"}]}]},
    }
    settings = json.loads(json.dumps(original))

    reporter.add_beacon_entries(settings, hook)
    assert len(settings["hooks"]) == len(reporter.HOOK_STATUS)
    assert len(settings["hooks"]["Stop"]) == 2  # the user's entry is untouched

    reporter.strip_beacon_entries(settings, hook)  # a re-install strips first
    reporter.add_beacon_entries(settings, hook)
    assert reporter.strip_beacon_entries(settings, hook) == len(reporter.HOOK_STATUS)
    assert settings == original


def test_env_file_merge_keeps_user_lines(reporter: ModuleType, tmp_path: Path) -> None:
    env = tmp_path / "env"
    env.write_text("# mine\nBEACON_URL='old'\nBEACON_TLS_ALLOW_LEGACY_CA=1\n")
    reporter.merge_env_file(env, {"BEACON_URL": "https://new", "BEACON_MACHINE": "it's"})
    assert env.read_text() == (
        "# mine\nBEACON_URL='https://new'\nBEACON_TLS_ALLOW_LEGACY_CA=1\n"
        "BEACON_MACHINE='it'\"'\"'s'\n"
    )
    assert env.stat().st_mode & 0o777 == 0o600


# --- git context --------------------------------------------------------------

GIT = [
    "git",
    "-c",
    "user.name=t",
    "-c",
    "user.email=t@example.invalid",
    "-c",
    "init.defaultBranch=main",
]


def _repo(path: Path, origin: str | None) -> Path:
    subprocess.run([*GIT, "init", "-q", str(path)], check=True)
    subprocess.run(
        [*GIT, "-C", str(path), "commit", "-q", "--allow-empty", "-m", "init"], check=True
    )
    if origin is not None:
        subprocess.run([*GIT, "-C", str(path), "remote", "add", "origin", origin], check=True)
    return path


def test_git_info_sends_the_remote_without_credentials(
    reporter: ModuleType, tmp_path: Path
) -> None:
    repo = _repo(tmp_path / "repo", "https://user:tok_SECRET@github.com/Example/Demo.git")
    cache = tmp_path / "cache.json"

    info = reporter.git_info(str(repo), "SessionStart", now=1000.0, cache_path=cache)

    assert info["git_remote"] == "https://github.com/Example/Demo.git"
    assert info["git_branch"] == "main"
    assert len(info["git_head"]) >= 7
    assert "SECRET" not in cache.read_text()


def test_git_info_is_cached_including_not_a_repository(
    reporter: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path / "repo", "git@github.com:example/demo.git")
    plain = tmp_path / "not-a-repo"
    plain.mkdir()
    cache = tmp_path / "cache.json"
    reporter.git_info(str(repo), "Stop", now=1000.0, cache_path=cache)
    assert reporter.git_info(str(plain), "Stop", now=1000.0, cache_path=cache) == {}

    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(reporter, "run_git", lambda cwd, *args: calls.append(args))
    # Within the TTLs nothing runs git, for the repo or for the plain dir.
    assert reporter.git_info(str(repo), "Stop", now=1010.0, cache_path=cache)["git_remote"] == (
        "git@github.com:example/demo.git"
    )
    assert reporter.git_info(str(plain), "PreToolUse", now=1010.0, cache_path=cache) == {}
    assert calls == []

    # Branch and HEAD are refreshed only on the hooks a human looks at.
    reporter.git_info(str(repo), "PreToolUse", now=1100.0, cache_path=cache)
    assert calls == []
    reporter.git_info(str(repo), "UserPromptSubmit", now=1100.0, cache_path=cache)
    assert [c[0] for c in calls] == ["rev-parse", "rev-parse"]


def test_a_slow_git_is_abandoned(
    reporter: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "git"
    fake.write_text("#!/bin/sh\nsleep 5\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))

    started = time.monotonic()
    info = reporter.git_info(str(tmp_path), "Stop", now=1000.0, cache_path=tmp_path / "c.json")
    assert info == {}
    assert time.monotonic() - started < 2


def test_no_git_binary_and_a_corrupt_cache_are_harmless(
    reporter: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "cache.json"
    cache.write_text("{not json")
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert reporter.git_info(str(tmp_path), "Stop", now=1000.0, cache_path=cache) == {}
    assert json.loads(cache.read_text())[str(tmp_path)]["remote"] is None


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://user:tok@github.com/o/r.git", "https://github.com/o/r.git"),
        ("https://tok@github.com:8443/o/r", "https://github.com:8443/o/r"),
        ("ssh://git@github.com/o/r", "ssh://github.com/o/r"),
        ("git@github.com:o/r.git", "git@github.com:o/r.git"),
        ("https://github.com/o/r", "https://github.com/o/r"),
        ("https://u:p@host:notaport/x", None),
    ],
)
def test_strip_userinfo(reporter: ModuleType, url: str, expected: str | None) -> None:
    assert reporter.strip_userinfo(url) == expected
