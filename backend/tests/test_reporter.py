"""The reporter is a standalone script (it cannot import Beacon), so these
tests load it from its file and check it against the backend."""

import importlib.util
import json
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
