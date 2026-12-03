"""The reporter is a standalone script (it cannot import Beacon), so these
tests load it from its file and check it against the backend."""

import ast
import http.server
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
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


@pytest.mark.parametrize("hook", ["PreToolUse", "PostToolUse", "PermissionRequest"])
@pytest.mark.parametrize(
    ("tool", "tool_input", "expected"),
    [
        pytest.param("Bash", {"command": "uv run pytest -q"}, "Bash: uv run pytest -q", id="bash"),
        pytest.param(
            "Edit",
            {"file_path": "/repo/src/app.py", "old_string": "a"},
            "Edit: /repo/src/app.py",
            id="path",
        ),
        pytest.param(
            "Bash",
            {"command": "make test", "description": "Run the tests"},
            "Bash: make test",
            id="command-wins-over-description",
        ),
        pytest.param("Grep", {"pattern": "TODO", "path": "src"}, "Grep: TODO", id="grep"),
        pytest.param("Glob", {"pattern": "**/*.py"}, "Glob: **/*.py", id="glob"),
        pytest.param(
            "WebSearch", {"query": "python 3.9 eol"}, "WebSearch: python 3.9 eol", id="search"
        ),
        pytest.param(
            "Task", {"description": "Explore the repo"}, "Task: Explore the repo", id="task"
        ),
        pytest.param("Bash", {}, "Bash", id="empty-input"),
        pytest.param("Bash", None, "Bash", id="null-input"),
        pytest.param("Bash", "ls -la", "Bash", id="string-input"),
        pytest.param("Bash", ["ls"], "Bash", id="list-input"),
        pytest.param(
            "Bash",
            {"command": "x" * 1500},
            ("Bash: " + "x" * 1500)[:999] + "…",
            id="long-command",
        ),
    ],
)
def test_a_tool_event_says_what_the_tool_did(
    reporter: ModuleType, hook: str, tool: str, tool_input: object, expected: str
) -> None:
    payload = {
        "tool_name": tool,
        "tool_input": tool_input,
        "tool_response": {"stdout": "SECRET-OUTPUT"},
    }

    assert reporter.build_message(hook, payload) == expected


def test_the_last_message_survives_the_tool_finishing(reporter: ModuleType) -> None:
    payload = {"tool_name": "Bash", "tool_input": {"command": "npm run build"}}

    assert reporter.build_message("PostToolUse", payload) == reporter.build_message(
        "PreToolUse", payload
    )


def test_a_failed_tool_still_reports_the_response(reporter: ModuleType) -> None:
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": "false"},
        "tool_response": "exit status 1",
    }

    assert reporter.build_message("PostToolUseFailure", payload) == "Bash: exit status 1"


# Per hook: how a text of the given length is put into the hook's payload, what the message starts
# with before that text, and the longest message the hook may send.
LIMITS: dict[str, tuple[Callable[[str], dict], str, int]] = {
    "PreToolUse": (lambda t: {"tool_name": "Bash", "tool_input": {"command": t}}, "Bash: ", 1000),
    "PostToolUse": (lambda t: {"tool_name": "Bash", "tool_input": {"command": t}}, "Bash: ", 1000),
    "PermissionRequest": (
        lambda t: {"tool_name": "Bash", "tool_input": {"command": t}},
        "Bash: ",
        1000,
    ),
    "PostToolUseFailure": (lambda t: {"tool_name": "Bash", "tool_response": t}, "Bash: ", 1000),
    "UserPromptSubmit": (lambda t: {"prompt": t}, "", 2000),
    "Notification": (lambda t: {"message": t}, "", 2000),
    "Stop": (lambda t: {"last_assistant_message": t}, "", 8000),
}


@pytest.mark.parametrize("hook", LIMITS)
def test_a_message_at_its_limit_is_sent_whole(reporter: ModuleType, hook: str) -> None:
    payload_for, prefix, limit = LIMITS[hook]
    body = "x" * (limit - len(prefix))

    message = reporter.build_message(hook, payload_for(body))

    assert message == prefix + body
    assert len(message) == limit
    assert not message.endswith("…")


@pytest.mark.parametrize("hook", LIMITS)
@pytest.mark.parametrize("extra", [1, 5000])
def test_a_message_over_its_limit_is_cut_and_marked(
    reporter: ModuleType, hook: str, extra: int
) -> None:
    payload_for, prefix, limit = LIMITS[hook]
    body = "x" * (limit - len(prefix) + extra)

    message = reporter.build_message(hook, payload_for(body))

    # The marker counts towards the limit: the total is still at most `limit`.
    assert message == (prefix + body)[: limit - 1] + "…"
    assert len(message) == limit


@pytest.mark.parametrize("hook", ["UserPromptSubmit", "Stop", "Notification"])
def test_an_empty_or_absent_text_is_not_marked(reporter: ModuleType, hook: str) -> None:
    assert reporter.build_message(hook, {}) in ("", None)


def test_the_error_type_is_sent_as_it_is(reporter: ModuleType) -> None:
    assert reporter.build_message("StopFailure", {"error_type": "rate_limit"}) == "rate_limit"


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


def test_transcript_tail_reads_omp_session_files(reporter: ModuleType, tmp_path: Path) -> None:
    """omp's lines are ``type: message`` with the role inside; tool results have their own role."""
    lines = [
        {"type": "session", "id": "sess-1", "cwd": "/work"},
        {"type": "message", "message": {"role": "user", "content": "fix the tests"}},
        {
            "type": "message",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "private musings"},
                    {
                        "type": "toolCall",
                        "id": "c1",
                        "name": "bash",
                        "arguments": {"command": "ls"},
                    },
                ],
            },
        },
        {
            "type": "message",
            "message": {"role": "toolResult", "content": [{"type": "text", "text": "file.txt"}]},
        },
        {"type": "custom", "customType": "note", "data": {}},
        {
            "type": "message",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "All"},
                    {"type": "toolCall", "id": "c2", "name": "read", "arguments": {}},
                    {"type": "text", "text": "green."},
                ],
            },
        },
        {
            "type": "message",
            "message": {"role": "user", "content": [{"type": "text", "text": "ok"}]},
        },
    ]
    path = tmp_path / "omp.jsonl"
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\nnot json\n")
    assert reporter.read_transcript(str(path)) == [
        {"role": "user", "text": "fix the tests"},
        {"role": "assistant", "text": "All\ngreen."},
        {"role": "user", "text": "ok"},
    ]


def test_a_line_nested_too_deep_is_skipped_like_any_unreadable_line(
    reporter: ModuleType, tmp_path: Path
) -> None:
    # json.loads raises RecursionError, not ValueError, on deep nesting; uncaught, it would drop
    # the whole event, not just the transcript.
    deep = '{"type": "message", "x": ' + "[" * 100_000 + "]" * 100_000 + "}"
    turn = {"type": "message", "message": {"role": "user", "content": "still here"}}
    path = tmp_path / "deep.jsonl"
    path.write_text(deep + "\n" + json.dumps(turn) + "\n")

    assert reporter.read_transcript(str(path)) == [{"role": "user", "text": "still here"}]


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


def test_private_files_are_0600_even_if_they_existed_wider(
    reporter: ModuleType, tmp_path: Path
) -> None:
    # write_atomic keeps an existing file's mode (right for the user's own
    # settings.json); the token must never inherit a 0644 left by an old install.
    token = tmp_path / "token"
    token.write_text("old\n")
    token.chmod(0o644)

    reporter.write_private(token, "new-token\n")

    assert token.read_text() == "new-token\n"
    assert token.stat().st_mode & 0o777 == 0o600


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


# --- hook output: capabilities and the allowlist -------------------------------

CONTEXT_ANSWER = {
    "hook_output": {
        "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "hello"}
    }
}
ALLOW_ANSWER = {
    "hook_output": {
        "hookSpecificOutput": {
            "hookEventName": "PermissionRequest",
            "decision": {"behavior": "allow"},
        }
    },
    "granted_tool": "Bash",
}
ALL_CAPS = ["context", "directives", "permissions"]


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, ["context"]),
        ({"BEACON_HOOK_CONTEXT": "0"}, []),
        ({"BEACON_LEDGER_DIGEST": "0"}, []),  # the older name still works
        ({"BEACON_LEDGER_DIGEST": "0", "BEACON_HOOK_CONTEXT": "1"}, ["context"]),
        ({"BEACON_DIRECTIVES": "1"}, ["context", "directives"]),
        (
            {"BEACON_DIRECTIVES": "1", "BEACON_PERMISSIONS": "true"},
            ["context", "directives", "permissions"],
        ),
        ({"BEACON_PERMISSIONS": "nope"}, ["context"]),
    ],
)
def test_capabilities(reporter: ModuleType, env: dict[str, str], expected: list[str]) -> None:
    assert reporter.capabilities(env) == expected


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"BEACON_TOOL": "omp"}, ["context"]),
        ({"BEACON_TOOL": "omp", "BEACON_OMP_CONTEXT": "0"}, []),
        ({"BEACON_TOOL": "omp", "BEACON_OMP_DIRECTIVES": "1"}, ["context", "directives"]),
        (
            {"BEACON_TOOL": "omp", "BEACON_OMP_CONTEXT": "0", "BEACON_OMP_DIRECTIVES": "yes"},
            ["directives"],
        ),
        # Claude Code's switches (they live in the same ~/.beacon/env) never reach omp.
        (
            {
                "BEACON_TOOL": "omp",
                "BEACON_HOOK_CONTEXT": "0",
                "BEACON_DIRECTIVES": "1",
                "BEACON_PERMISSIONS": "1",
            },
            ["context"],
        ),
        # ... and omp's switches never reach Claude Code.
        ({"BEACON_OMP_CONTEXT": "0", "BEACON_OMP_DIRECTIVES": "1"}, ["context"]),
        ({"BEACON_TOOL": "claude-code", "BEACON_DIRECTIVES": "1"}, ["context", "directives"]),
        # An invalid tool name falls back to Claude Code's switches.
        ({"BEACON_TOOL": "not valid!", "BEACON_OMP_CONTEXT": "0"}, ["context"]),
    ],
)
def test_capabilities_per_tool(
    reporter: ModuleType, env: dict[str, str], expected: list[str]
) -> None:
    assert reporter.capabilities(env) == expected


@pytest.mark.parametrize("omp_directives", ["", "1"])
def test_omp_never_asks_for_permissions(reporter: ModuleType, omp_directives: str) -> None:
    env = {"BEACON_TOOL": "omp", "BEACON_OMP_DIRECTIVES": omp_directives, "BEACON_PERMISSIONS": "1"}
    assert "permissions" not in reporter.capabilities(env)


def test_an_omp_reporter_prints_no_permission_answer(reporter: ModuleType) -> None:
    caps = reporter.capabilities({"BEACON_TOOL": "omp", "BEACON_OMP_DIRECTIVES": "1"})
    out = reporter.checked_output("PermissionRequest", {"tool_name": "Bash"}, ALLOW_ANSWER, caps)
    assert out is None


def _with(answer: dict, **changes: object) -> dict:
    """A deep copy of ``answer`` with ``hookSpecificOutput`` fields changed;
    a value of ... removes the field."""
    copy = json.loads(json.dumps(answer))
    specific = copy["hook_output"]["hookSpecificOutput"]
    for key, value in changes.items():
        if value is ...:
            specific.pop(key)
        else:
            specific[key] = value
    return copy


@pytest.mark.parametrize("hook", ["SessionStart", "UserPromptSubmit", "Stop"])
def test_context_is_printed_on_the_hooks_that_take_it(reporter: ModuleType, hook: str) -> None:
    answer = _with(CONTEXT_ANSWER, hookEventName=hook)
    assert reporter.checked_output(hook, {}, answer, ["context"]) == answer["hook_output"]


def test_an_exact_allow_for_the_asked_tool_is_printed(reporter: ModuleType) -> None:
    out = reporter.checked_output(
        "PermissionRequest", {"tool_name": "Bash"}, ALLOW_ANSWER, ALL_CAPS
    )
    assert out == ALLOW_ANSWER["hook_output"]
    assert "granted_tool" not in json.dumps(out)


@pytest.mark.parametrize(
    ("hook", "payload", "answer", "caps"),
    [
        # wrong or missing hookEventName
        ("Stop", {}, CONTEXT_ANSWER, ALL_CAPS),
        ("SessionStart", {}, _with(CONTEXT_ANSWER, hookEventName=...), ALL_CAPS),
        # an extra key, inside or outside
        ("SessionStart", {}, _with(CONTEXT_ANSWER, continueReasoning=True), ALL_CAPS),
        ("SessionStart", {}, {**CONTEXT_ANSWER, "extra": 1}, ALL_CAPS),
        (
            "SessionStart",
            {},
            {"hook_output": {**CONTEXT_ANSWER["hook_output"], "decision": "block"}},
            ALL_CAPS,
        ),
        # non-string, empty or too long context
        ("SessionStart", {}, _with(CONTEXT_ANSWER, additionalContext=["x"]), ALL_CAPS),
        ("SessionStart", {}, _with(CONTEXT_ANSWER, additionalContext=""), ALL_CAPS),
        ("SessionStart", {}, _with(CONTEXT_ANSWER, additionalContext="x" * 10_001), ALL_CAPS),
        # context on a hook that cannot take it
        ("PreToolUse", {}, _with(CONTEXT_ANSWER, hookEventName="PreToolUse"), ALL_CAPS),
        # Beacon's block shape is never printed, on Stop or elsewhere
        ("Stop", {}, {"hook_output": {"decision": "block", "reason": "go on"}}, ALL_CAPS),
        # context switched off locally
        ("SessionStart", {}, CONTEXT_ANSWER, ["permissions"]),
        # permission: wrong tool, no tool, extra decision keys, switch off
        ("PermissionRequest", {"tool_name": "Edit"}, ALLOW_ANSWER, ALL_CAPS),
        ("PermissionRequest", {}, ALLOW_ANSWER, ALL_CAPS),
        (
            "PermissionRequest",
            {"tool_name": "Bash"},
            {**ALLOW_ANSWER, "granted_tool": None},
            ALL_CAPS,
        ),
        (
            "PermissionRequest",
            {"tool_name": "Bash"},
            _with(ALLOW_ANSWER, decision={"behavior": "allow", "updatedPermissions": []}),
            ALL_CAPS,
        ),
        (
            "PermissionRequest",
            {"tool_name": "Bash"},
            _with(ALLOW_ANSWER, decision={"behavior": "allow", "updatedInput": {}}),
            ALL_CAPS,
        ),
        (
            "PermissionRequest",
            {"tool_name": "Bash"},
            _with(ALLOW_ANSWER, decision="allow"),
            ALL_CAPS,
        ),
        ("PermissionRequest", {"tool_name": "Bash"}, ALLOW_ANSWER, ["context", "directives"]),
        # a grant riding on a context answer
        ("SessionStart", {}, {**CONTEXT_ANSWER, "granted_tool": "Bash"}, ALL_CAPS),
        # not even an object
        ("SessionStart", {}, ["hook_output"], ALL_CAPS),
    ],
)
def test_anything_else_prints_nothing(
    reporter: ModuleType, hook: str, payload: dict, answer: object, caps: list[str]
) -> None:
    assert reporter.checked_output(hook, payload, answer, caps) is None


# --- which agent, and when ------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "claude-code"),
        ("", "claude-code"),
        ("omp", "omp"),
        ("my_agent-2.0", "my_agent-2.0"),
        ("a" * 64, "a" * 64),
        ("a" * 65, "claude-code"),
        ("has space", "claude-code"),
        ("slash/name", "claude-code"),
        ("omp\n", "claude-code"),
        ("ömp", "claude-code"),
    ],
)
def test_the_tool_comes_from_the_environment_if_valid(
    reporter: ModuleType, monkeypatch: pytest.MonkeyPatch, value: str | None, expected: str
) -> None:
    if value is None:
        monkeypatch.delenv("BEACON_TOOL", raising=False)
    else:
        monkeypatch.setenv("BEACON_TOOL", value)
    event = reporter.build_event("Stop", {"session_id": "s-1"})
    assert event["tool"] == expected
    assert IngestEvent.model_validate(event).tool == expected


NOW = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-06-01T11:59:30.123Z", "2026-06-01T11:59:30.123000+00:00"),
        ("2026-06-01T13:00:00+01:00", "2026-06-01T12:00:00+00:00"),
        ("2026-06-01T11:00:00-02:00", "2026-06-01T13:00:00+00:00"),
        ("2026-06-01T11:00:00+00:00", "2026-06-01T11:00:00+00:00"),
        # Edges of the accepted window: a day ahead, a week back.
        ("2026-06-02T11:59:59+00:00", "2026-06-02T11:59:59+00:00"),
        ("2026-05-25T12:00:01+00:00", "2026-05-25T12:00:01+00:00"),
    ],
)
def test_a_valid_beacon_timestamp_is_used(reporter: ModuleType, value: str, expected: str) -> None:
    assert reporter.event_timestamp({"beacon_timestamp": value}, NOW) == expected


@pytest.mark.parametrize(
    "value",
    [
        "2026-06-01T11:59:30",  # no timezone
        "2026-06-01",  # a date only
        "garbage",
        "",
        "2026-13-45T99:99:99Z",
        "2026-06-02T12:00:01+00:00",  # more than 24 hours ahead
        "2027-01-01T00:00:00Z",
        "2026-05-25T11:59:59+00:00",  # more than 7 days old
        "2020-01-01T00:00:00Z",
        "0001-01-01T00:00:00+14:00",  # overflows when converted to UTC
        None,
        1_780_000_000,
        ["2026-06-01T11:59:30Z"],
        {"a": 1},
        True,
    ],
)
def test_any_other_beacon_timestamp_means_now(reporter: ModuleType, value: object) -> None:
    assert reporter.event_timestamp({"beacon_timestamp": value}, NOW) == NOW.isoformat()


def test_no_beacon_timestamp_means_now(reporter: ModuleType) -> None:
    assert reporter.event_timestamp({}, NOW) == NOW.isoformat()
    before = datetime.now(UTC)
    stamped = datetime.fromisoformat(reporter.event_timestamp({}))
    assert before <= stamped <= before + timedelta(minutes=5)


def test_the_event_carries_the_agents_own_timestamp(reporter: ModuleType) -> None:
    moment = (datetime.now(UTC) - timedelta(hours=2)).replace(microsecond=0)
    event = reporter.build_event(
        "PostToolUse", {"session_id": "s-1", "beacon_timestamp": moment.isoformat()}
    )
    assert event["timestamp"] == moment.isoformat()
    assert IngestEvent.model_validate(event).timestamp == moment


# --- end to end: the real script against a fake Beacon ------------------------


class _FakeBeacon(http.server.BaseHTTPRequestHandler):
    """Answers every request with the server's ``answer`` and records it: a
    POST as (headers, JSON body), a GET as (headers, path with query)."""

    def do_POST(self) -> None:  # noqa: N802 (the stdlib's naming)
        length = int(self.headers["Content-Length"])
        self.server.seen.append(  # type: ignore[attr-defined]
            (dict(self.headers), json.loads(self.rfile.read(length)))
        )
        self._answer()

    def do_GET(self) -> None:  # noqa: N802 (the stdlib's naming)
        self.server.seen.append((dict(self.headers), self.path))  # type: ignore[attr-defined]
        self._answer()

    def _answer(self) -> None:
        # An answer is (status, body) or (status, body, headers). A body of
        # bytes is sent as it is; anything else as JSON. ``routes`` answers
        # some paths (without the query) differently from the rest.
        routes = self.server.routes  # type: ignore[attr-defined]
        answer = routes.get(self.path.split("?")[0], self.server.answer)  # type: ignore[attr-defined]
        status, body, headers = (*answer, {})[:3]
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        if isinstance(body, bytes):
            self.wfile.write(body)
        elif body is not None:
            self.wfile.write(json.dumps(body).encode())

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def fake_beacon() -> Iterator[http.server.HTTPServer]:
    server = http.server.HTTPServer(("127.0.0.1", 0), _FakeBeacon)
    server.seen = []  # type: ignore[attr-defined]
    server.answer = (204, None)  # type: ignore[attr-defined]
    server.routes = {}  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()


def _run_hook(
    server: http.server.HTTPServer, tmp_path: Path, hook: str, payload: dict, **env: str
) -> subprocess.CompletedProcess[str]:
    token = tmp_path / "token"
    token.write_text("bm_test\n")
    return subprocess.run(
        [sys.executable, str(REPORTER), "report", "--hook-type", hook],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=20,
        env={
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(tmp_path),
            "BEACON_URL": f"http://127.0.0.1:{server.server_port}",
            "BEACON_TOKEN_FILE": str(token),
            "BEACON_MACHINE": "test-machine",
            "BEACON_GIT": "0",
            **env,
        },
    )


def test_stdout_is_exactly_the_checked_answer(
    fake_beacon: http.server.HTTPServer, tmp_path: Path
) -> None:
    fake_beacon.answer = (200, CONTEXT_ANSWER)  # type: ignore[attr-defined]
    done = _run_hook(fake_beacon, tmp_path, "SessionStart", {"session_id": "s", "cwd": "/w"})
    assert done.returncode == 0
    assert done.stdout.splitlines() == [json.dumps(CONTEXT_ANSWER["hook_output"])]
    headers, _ = fake_beacon.seen[0]  # type: ignore[attr-defined]
    assert headers["X-Beacon-Hook-Output"] == "context"


def test_a_forged_answer_prints_nothing(
    fake_beacon: http.server.HTTPServer, tmp_path: Path
) -> None:
    fake_beacon.answer = (  # type: ignore[attr-defined]
        200,
        _with(CONTEXT_ANSWER, hookEventName="UserPromptSubmit"),
    )
    done = _run_hook(fake_beacon, tmp_path, "SessionStart", {"session_id": "s"})
    assert (done.returncode, done.stdout) == (0, "")


def test_no_capabilities_means_no_header_and_nothing_printed(
    fake_beacon: http.server.HTTPServer, tmp_path: Path
) -> None:
    fake_beacon.answer = (200, CONTEXT_ANSWER)  # type: ignore[attr-defined]
    done = _run_hook(
        fake_beacon, tmp_path, "SessionStart", {"session_id": "s"}, BEACON_HOOK_CONTEXT="0"
    )
    assert (done.returncode, done.stdout) == (0, "")
    headers, _ = fake_beacon.seen[0]  # type: ignore[attr-defined]
    assert "X-Beacon-Hook-Output" not in headers


def test_an_omp_hook_reports_as_omp_with_its_own_switches(
    fake_beacon: http.server.HTTPServer, tmp_path: Path
) -> None:
    fake_beacon.answer = (200, CONTEXT_ANSWER)  # type: ignore[attr-defined]
    moment = (datetime.now(UTC) - timedelta(minutes=3)).replace(microsecond=0)
    done = _run_hook(
        fake_beacon,
        tmp_path,
        "SessionStart",
        {"session_id": "s", "cwd": "/w", "beacon_timestamp": moment.isoformat()},
        BEACON_TOOL="omp",
        BEACON_HOOK_CONTEXT="0",  # Claude Code's switch: ignored for omp
        BEACON_PERMISSIONS="1",
        BEACON_OMP_DIRECTIVES="1",
    )
    assert done.returncode == 0
    assert done.stdout.splitlines() == [json.dumps(CONTEXT_ANSWER["hook_output"])]
    headers, body = fake_beacon.seen[0]  # type: ignore[attr-defined]
    assert headers["X-Beacon-Hook-Output"] == "context,directives"
    assert (body["tool"], body["timestamp"]) == ("omp", moment.isoformat())


PERMISSION = {"session_id": "s", "tool_name": "Bash", "tool_input": {"command": "make"}}


def test_a_grant_for_the_asked_tool_is_printed_without_the_tool(
    fake_beacon: http.server.HTTPServer, tmp_path: Path
) -> None:
    fake_beacon.answer = (200, ALLOW_ANSWER)  # type: ignore[attr-defined]
    done = _run_hook(fake_beacon, tmp_path, "PermissionRequest", PERMISSION, BEACON_PERMISSIONS="1")
    assert done.stdout.splitlines() == [json.dumps(ALLOW_ANSWER["hook_output"])]
    assert "granted_tool" not in done.stdout
    headers, event = fake_beacon.seen[0]  # type: ignore[attr-defined]
    assert headers["X-Beacon-Hook-Output"] == "context,permissions"
    assert event["tool_name"] == "Bash"


@pytest.mark.parametrize(
    ("asked", "env"),
    [
        ("Edit", {"BEACON_PERMISSIONS": "1"}),  # a grant for Bash never approves Edit
        ("bash", {"BEACON_PERMISSIONS": "1"}),  # exact equality, not case-insensitive
        ("Bash", {}),  # the local switch is off
        ("Bash", {"BEACON_DIRECTIVES": "1"}),  # briefs do not imply permissions
    ],
)
def test_a_grant_is_printed_only_for_the_exact_tool_with_the_switch_on(
    fake_beacon: http.server.HTTPServer, tmp_path: Path, asked: str, env: dict[str, str]
) -> None:
    fake_beacon.answer = (200, ALLOW_ANSWER)  # type: ignore[attr-defined]
    done = _run_hook(
        fake_beacon, tmp_path, "PermissionRequest", {**PERMISSION, "tool_name": asked}, **env
    )
    assert (done.returncode, done.stdout) == (0, "")


@pytest.mark.parametrize(
    "answer",
    [
        _with(ALLOW_ANSWER, decision={"behavior": "deny"}),
        _with(ALLOW_ANSWER, decision={"behavior": "allow", "message": "ok"}),
        _with(ALLOW_ANSWER, hookEventName="PreToolUse"),
        {**ALLOW_ANSWER, "granted_tool": 1},
        {**ALLOW_ANSWER, "granted_tool": "*"},
        {"hook_output": ALLOW_ANSWER["hook_output"]},  # no granted_tool at all
    ],
)
def test_any_other_permission_answer_prints_nothing(reporter: ModuleType, answer: dict) -> None:
    out = reporter.checked_output("PermissionRequest", {"tool_name": "Bash"}, answer, ALL_CAPS)
    assert out is None


def test_stop_reports_stop_hook_active(fake_beacon: http.server.HTTPServer, tmp_path: Path) -> None:
    _run_hook(fake_beacon, tmp_path, "Stop", {"session_id": "s", "stop_hook_active": True})
    _, event = fake_beacon.seen[0]  # type: ignore[attr-defined]
    assert event["stop_hook_active"] is True


def test_mcp_headers_prints_the_token_as_a_header(tmp_path: Path) -> None:
    token = tmp_path / "token"
    token.write_text("bm_secret\n")
    done = subprocess.run(
        [sys.executable, str(REPORTER), "mcp-headers"],
        capture_output=True,
        text=True,
        env={"PATH": os.environ.get("PATH", ""), "BEACON_TOKEN_FILE": str(token)},
    )
    assert done.returncode == 0
    assert json.loads(done.stdout) == {"Authorization": "Bearer bm_secret"}

    missing = subprocess.run(
        [sys.executable, str(REPORTER), "mcp-headers"],
        capture_output=True,
        text=True,
        env={"PATH": os.environ.get("PATH", ""), "BEACON_TOKEN_FILE": str(tmp_path / "none")},
    )
    assert missing.returncode == 1
    assert missing.stdout == ""


# --- the hook must never fail ------------------------------------------------
# Claude Code reads exit code 2 from a hook as "block this tool call", and any
# stdout as the hook's answer. Whatever goes wrong here (Beacon down, a wrong
# answer, a broken environment), the reporter has to exit 0 and print nothing.


def test_it_parses_as_python_3_9() -> None:
    # The reporter runs on whatever python3 a machine has (macOS ships 3.9).
    ast.parse(REPORTER.read_text(), feature_version=(3, 9))


def _closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.mark.parametrize(
    "answer",
    [
        (500, {"detail": "boom"}),
        (401, {"detail": "bad token"}),
        (403, None),
        (200, "not an object"),
        (200, [1, 2, 3]),
        (200, {"hook_output": "not an object"}),
        (200, {"hook_output": {"hookSpecificOutput": "nope"}}),
    ],
    ids=["500", "401", "403", "string", "list", "bad-hook-output", "bad-specific-output"],
)
def test_a_bad_answer_never_fails_the_hook(
    fake_beacon: http.server.HTTPServer, tmp_path: Path, answer: tuple[int, object]
) -> None:
    fake_beacon.answer = answer  # type: ignore[attr-defined]
    done = _run_hook(fake_beacon, tmp_path, "SessionStart", {"session_id": "s", "cwd": "/w"})
    assert (done.returncode, done.stdout) == (0, "")


def test_beacon_being_down_never_fails_the_hook(
    fake_beacon: http.server.HTTPServer, tmp_path: Path
) -> None:
    done = _run_hook(
        fake_beacon,
        tmp_path,
        "Stop",
        {"session_id": "s"},
        BEACON_URL=f"http://127.0.0.1:{_closed_port()}",
    )
    assert (done.returncode, done.stdout) == (0, "")


@pytest.mark.parametrize("stdin", ["", "not json", "[1, 2]", "null", '"text"'])
def test_a_broken_hook_payload_never_fails_the_hook(
    fake_beacon: http.server.HTTPServer, tmp_path: Path, stdin: str
) -> None:
    done = subprocess.run(
        [sys.executable, str(REPORTER), "report", "--hook-type", "Stop"],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=20,
        env={
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(tmp_path),
            "BEACON_URL": f"http://127.0.0.1:{fake_beacon.server_port}",
        },
    )
    assert (done.returncode, done.stdout) == (0, "")


@pytest.mark.parametrize(
    "argv",
    [
        ["report"],
        ["report", "--bogus"],
        ["report", "--hook-type"],
        ["report", "--hook-type", "X", "y"],
    ],
    ids=["no-hook-type", "unknown-flag", "missing-value", "extra-argument"],
)
def test_bad_arguments_never_fail_the_hook(tmp_path: Path, argv: list[str]) -> None:
    # argparse exits 2 on bad arguments; for a hook that would block the tool call.
    done = subprocess.run(
        [sys.executable, str(REPORTER), *argv],
        input="{}",
        capture_output=True,
        text=True,
        timeout=20,
        env={"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path)},
    )
    assert (done.returncode, done.stdout) == (0, "")


def test_the_hook_wrapper_without_python3_is_a_silent_no_op(tmp_path: Path) -> None:
    hook = REPORTER.parent / "beacon-hook.sh"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # Only what the wrapper itself needs; no python3 anywhere on the PATH.
    (bin_dir / "dirname").symlink_to(shutil.which("dirname") or "/usr/bin/dirname")
    done = subprocess.run(
        [shutil.which("bash") or "/bin/bash", str(hook), "Stop"],
        input="{}",
        capture_output=True,
        text=True,
        timeout=20,
        env={"PATH": str(bin_dir), "HOME": str(tmp_path)},
    )
    assert (done.returncode, done.stdout) == (0, "")


# --- waiting: is an operator's reply waiting for this session? -----------------
# omp's extension runs `beacon-hook.sh @waiting` while its session is idle. The
# answer must always be exactly one JSON line and exit 0: anything that goes
# wrong means "nothing is waiting", never an error in the session.

OMP_DIRECTIVES = {"BEACON_TOOL": "omp", "BEACON_OMP_DIRECTIVES": "1"}
NOTHING = '{"waiting": []}'


def _waiting_env(server: http.server.HTTPServer, tmp_path: Path, **env: str) -> dict[str, str]:
    token = tmp_path / "token"
    token.write_text("bm_test\n")
    return {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path),
        "BEACON_URL": f"http://127.0.0.1:{server.server_port}",
        "BEACON_TOKEN_FILE": str(token),
        "BEACON_MACHINE": "test machine",
        **env,
    }


def _run_waiting(
    server: http.server.HTTPServer, tmp_path: Path, stdin: str, **env: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(REPORTER), "waiting"],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=20,
        env=_waiting_env(server, tmp_path, **env),
    )


def test_waiting_prints_the_ids_beacon_names(
    fake_beacon: http.server.HTTPServer, tmp_path: Path
) -> None:
    fake_beacon.answer = (200, {"message_ids": ["a1b2", "c3d4"]})  # type: ignore[attr-defined]
    done = _run_waiting(fake_beacon, tmp_path, '{"session_id": "s 1/x"}', **OMP_DIRECTIVES)

    assert (done.returncode, done.stdout.splitlines()) == (0, ['{"waiting": ["a1b2", "c3d4"]}'])
    [(headers, path)] = fake_beacon.seen  # type: ignore[attr-defined]
    assert path == "/api/sessions/s%201%2Fx/waiting-replies?machine=test+machine"
    assert headers["Authorization"] == "Bearer bm_test"


def test_waiting_signs_a_session_token_without_a_machine_token(
    fake_beacon: http.server.HTTPServer, tmp_path: Path
) -> None:
    fake_beacon.answer = (200, {"message_ids": []})  # type: ignore[attr-defined]
    done = _run_waiting(
        fake_beacon,
        tmp_path,
        '{"session_id": "s-1"}',
        BEACON_TOKEN_FILE=str(tmp_path / "missing"),
        BEACON_INGEST_SECRET="shared",
        **OMP_DIRECTIVES,
    )

    assert done.stdout == NOTHING + "\n"
    [(headers, _)] = fake_beacon.seen  # type: ignore[attr-defined]
    token = headers["Authorization"].removeprefix("Bearer ")
    claims = verify_token(token, "shared", int(time.time()))
    assert (claims.machine, claims.session_id) == ("test machine", "s-1")


def test_claude_codes_own_switch_lets_it_ask_too(
    fake_beacon: http.server.HTTPServer, tmp_path: Path
) -> None:
    fake_beacon.answer = (200, {"message_ids": ["a1"]})  # type: ignore[attr-defined]
    done = _run_waiting(fake_beacon, tmp_path, '{"session_id": "s"}', BEACON_DIRECTIVES="1")

    assert done.stdout == '{"waiting": ["a1"]}\n'


@pytest.mark.parametrize(
    "env",
    [
        {},  # Claude Code without BEACON_DIRECTIVES
        {"BEACON_TOOL": "omp"},  # omp without BEACON_OMP_DIRECTIVES
        {"BEACON_TOOL": "omp", "BEACON_DIRECTIVES": "1"},  # Claude Code's switch, not omp's
        {"BEACON_TOOL": "omp", "BEACON_OMP_DIRECTIVES": "0"},
    ],
    ids=["claude-code-off", "omp-off", "claude-switch-for-omp", "omp-explicitly-off"],
)
def test_waiting_asks_nothing_while_directives_are_off(
    fake_beacon: http.server.HTTPServer, tmp_path: Path, env: dict[str, str]
) -> None:
    fake_beacon.answer = (200, {"message_ids": ["a1"]})  # type: ignore[attr-defined]
    done = _run_waiting(fake_beacon, tmp_path, '{"session_id": "s"}', **env)

    assert (done.returncode, done.stdout) == (0, NOTHING + "\n")
    assert fake_beacon.seen == []  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "stdin",
    ["", "not json", "[1, 2]", "null", '{"session_id": 5}', '{"session_id": ""}', "{}"]
    + [json.dumps({"session_id": "s" * 201})],
    ids=["empty", "not-json", "list", "null", "number", "empty-id", "no-id", "long-id"],
)
def test_waiting_without_a_usable_session_id_asks_nothing(
    fake_beacon: http.server.HTTPServer, tmp_path: Path, stdin: str
) -> None:
    done = _run_waiting(fake_beacon, tmp_path, stdin, **OMP_DIRECTIVES)

    assert (done.returncode, done.stdout) == (0, NOTHING + "\n")
    assert fake_beacon.seen == []  # type: ignore[attr-defined]


def test_waiting_without_a_credential_asks_nothing(
    fake_beacon: http.server.HTTPServer, tmp_path: Path
) -> None:
    done = _run_waiting(
        fake_beacon,
        tmp_path,
        '{"session_id": "s"}',
        BEACON_TOKEN_FILE=str(tmp_path / "missing"),
        **OMP_DIRECTIVES,
    )

    assert (done.returncode, done.stdout) == (0, NOTHING + "\n")
    assert fake_beacon.seen == []  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "answer",
    [
        (500, {"detail": "boom"}),
        (401, {"detail": "bad token"}),
        (403, None),
        (204, None),
        (200, "not an object"),
        (200, ["a1"]),
        (200, {"message_ids": "a1"}),
        (200, {"message_ids": [1]}),
        (200, {"message_ids": ["a1", "not an id!"]}),
        (200, {"message_ids": ["x" * 65]}),
        (200, {"message_ids": [f"m{n}" for n in range(11)]}),
        (200, {"message_ids": ["a1"], "text": "hello"}),
    ],
    ids=[
        "500",
        "401",
        "403",
        "204",
        "string",
        "list",
        "ids-not-a-list",
        "id-not-text",
        "id-with-odd-characters",
        "id-too-long",
        "too-many",
        "extra-field",
    ],
)
def test_waiting_takes_only_an_exact_answer(
    fake_beacon: http.server.HTTPServer, tmp_path: Path, answer: tuple[int, object]
) -> None:
    fake_beacon.answer = answer  # type: ignore[attr-defined]
    done = _run_waiting(fake_beacon, tmp_path, '{"session_id": "s"}', **OMP_DIRECTIVES)

    assert (done.returncode, done.stdout) == (0, NOTHING + "\n")


def test_waiting_with_beacon_down_says_nothing_is_waiting(
    fake_beacon: http.server.HTTPServer, tmp_path: Path
) -> None:
    done = _run_waiting(
        fake_beacon,
        tmp_path,
        '{"session_id": "s"}',
        BEACON_URL=f"http://127.0.0.1:{_closed_port()}",
        **OMP_DIRECTIVES,
    )

    assert (done.returncode, done.stdout) == (0, NOTHING + "\n")


def test_waiting_gives_up_on_a_silent_beacon_within_seconds(
    fake_beacon: http.server.HTTPServer, tmp_path: Path
) -> None:
    # A socket that accepts connections (the backlog does) but never answers.
    with socket.socket() as silent:
        silent.bind(("127.0.0.1", 0))
        silent.listen()
        started = time.monotonic()
        done = _run_waiting(
            fake_beacon,
            tmp_path,
            '{"session_id": "s"}',
            BEACON_URL=f"http://127.0.0.1:{silent.getsockname()[1]}",
            BEACON_TIMEOUT="30",  # report's own setting does not stretch the poll
            **OMP_DIRECTIVES,
        )
        elapsed = time.monotonic() - started

    assert (done.returncode, done.stdout) == (0, NOTHING + "\n")
    assert elapsed < 3


@pytest.mark.parametrize("argv", [["waiting", "--bogus"], ["waiting", "extra"]])
def test_waiting_with_bad_arguments_still_answers(tmp_path: Path, argv: list[str]) -> None:
    done = subprocess.run(
        [sys.executable, str(REPORTER), *argv],
        input='{"session_id": "s"}',
        capture_output=True,
        text=True,
        timeout=20,
        env={"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path)},
    )
    assert (done.returncode, done.stdout) == (0, NOTHING + "\n")


def _run_wrapper(
    tmp_path: Path, env: dict[str, str], *args: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [shutil.which("bash") or "/bin/bash", str(REPORTER.parent / "beacon-hook.sh"), *args],
        input='{"session_id": "s"}',
        capture_output=True,
        text=True,
        timeout=20,
        env=env,
    )


def test_the_hook_wrapper_answers_waiting_with_the_env_files_credential(
    fake_beacon: http.server.HTTPServer, tmp_path: Path
) -> None:
    fake_beacon.answer = (200, {"message_ids": ["a1"]})  # type: ignore[attr-defined]
    settings = _waiting_env(fake_beacon, tmp_path, **OMP_DIRECTIVES)
    # Everything but PATH and HOME comes from the env file, as on a machine.
    env_file = tmp_path / "env"
    env_file.write_text(
        "".join(f"{k}='{v}'\n" for k, v in settings.items() if k not in ("PATH", "HOME"))
    )
    env = {"PATH": settings["PATH"], "HOME": str(tmp_path), "BEACON_ENV_FILE": str(env_file)}

    done = _run_wrapper(tmp_path, env, "@waiting")

    assert (done.returncode, done.stdout) == (0, '{"waiting": ["a1"]}\n')
    [(headers, _)] = fake_beacon.seen  # type: ignore[attr-defined]
    assert headers["Authorization"] == "Bearer bm_test"


def test_the_hook_wrapper_answers_waiting_even_without_python3(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "dirname").symlink_to(shutil.which("dirname") or "/usr/bin/dirname")

    done = _run_wrapper(tmp_path, {"PATH": str(bin_dir), "HOME": str(tmp_path)}, "@waiting")

    assert (done.returncode, done.stdout) == (0, NOTHING + "\n")


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_waiting_never_follows_a_redirect(
    fake_beacon: http.server.HTTPServer, tmp_path: Path, status: int
) -> None:
    """A redirect would carry the machine's token to wherever it points."""
    fake_beacon.answer = (status, None, {"Location": "/moved"})  # type: ignore[attr-defined]
    fake_beacon.routes = {"/moved": (200, {"message_ids": ["a1"]})}  # type: ignore[attr-defined]

    done = _run_waiting(fake_beacon, tmp_path, '{"session_id": "s"}', **OMP_DIRECTIVES)

    assert (done.returncode, done.stdout) == (0, NOTHING + "\n")
    paths = [path for _, path in fake_beacon.seen]  # type: ignore[attr-defined]
    assert paths == ["/api/sessions/s/waiting-replies?machine=test+machine"]


def test_waiting_reads_no_more_than_a_short_answer(
    fake_beacon: http.server.HTTPServer, tmp_path: Path
) -> None:
    # Valid JSON naming a reply, but far longer than any real answer.
    body = b'{"message_ids": ["a1"]}' + b" " * (64 * 1024)
    fake_beacon.answer = (200, body)  # type: ignore[attr-defined]

    done = _run_waiting(fake_beacon, tmp_path, '{"session_id": "s"}', **OMP_DIRECTIVES)

    assert (done.returncode, done.stdout) == (0, NOTHING + "\n")


def test_the_hook_wrapper_becomes_the_reporter_for_waiting(tmp_path: Path) -> None:
    """The extension kills the process it started when it takes too long; that
    must be the reporter itself, not a shell that would leave it running."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "dirname").symlink_to(shutil.which("dirname") or "/usr/bin/dirname")
    # A stand-in python3 that prints its own process id.
    fake_python = bin_dir / "python3"
    fake_python.write_text('#!/bin/sh\necho "$$"\n')
    fake_python.chmod(0o755)
    wrapper = subprocess.Popen(
        [shutil.which("bash") or "/bin/bash", str(REPORTER.parent / "beacon-hook.sh"), "@waiting"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        text=True,
        env={"PATH": str(bin_dir), "HOME": str(tmp_path)},
    )
    out, _ = wrapper.communicate(timeout=20)

    assert out == f"{wrapper.pid}\n"
