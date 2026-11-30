"""The shared protocol fixtures, from Beacon's side (PLAN-004 §2.10). The
agent's suite loads the same files (agent/tests/test_protocol.py)."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from beacon.agents import protocol as proto
from beacon.domain.agents import ERROR_CODES, AgentActionKind
from tests.agent_helpers import frame

PROTOCOL_DIR = Path(__file__).resolve().parents[2] / "agent" / "protocol"
EXAMPLES = sorted((PROTOCOL_DIR / "examples").glob("*.json"))
INVALID = sorted((PROTOCOL_DIR / "invalid").glob("*.json"))
EVERY_MESSAGE = {**proto.AGENT_MESSAGES, **proto.SERVER_MESSAGES}


def _without_nulls(value: object) -> object:
    """Beacon leaves out null fields when it encodes; so may an example."""
    if isinstance(value, dict):
        return {k: _without_nulls(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_without_nulls(v) for v in value]
    return value


def test_the_fixtures_are_there() -> None:
    assert len(EXAMPLES) >= 10 and len(INVALID) >= 5


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.stem)
def test_every_example_validates(path: Path) -> None:
    envelope, message = proto.decode(path.read_text(), EVERY_MESSAGE)
    # Re-encoding gives the same data (defaults the example left out may be
    # added, so compare the example's own keys).
    again = json.loads(proto.encode(envelope.type, message))["data"]
    original = json.loads(path.read_text())["data"]
    for key, value in original.items():
        if key == "params":
            continue
        if value is not None:
            assert _without_nulls(again[key]) == _without_nulls(value), key


@pytest.mark.parametrize("path", INVALID, ids=lambda p: p.stem)
def test_every_invalid_example_is_refused(path: Path) -> None:
    with pytest.raises(proto.ProtocolError):
        proto.decode(path.read_text(), EVERY_MESSAGE)


def test_closed_sets_match_the_agent() -> None:
    """The agent's lists, read from its source, equal Beacon's."""
    source = (PROTOCOL_DIR.parent / "src" / "beacon_agent" / "protocol.py").read_text()
    for kind in AgentActionKind:
        assert f'"{kind.value}"' in source
    for code in ERROR_CODES:
        assert f'"{code}"' in source


@pytest.mark.parametrize("mode", ["bypassPermissions", "dontAsk", "auto"])
def test_permission_skipping_modes_are_refused(mode: str) -> None:
    with pytest.raises(ValueError):
        proto.validate_params(
            AgentActionKind.START_SESSION,
            {"mode": "headless", "cwd": "/w", "prompt": "x", "permission_mode": mode},
        )


def test_params_get_their_defaults() -> None:
    params = proto.validate_params(
        AgentActionKind.STOP_SESSION, {"session_id": "3F0C2A8E-5B7D-4C1E-9A6F-0D1E2F3A4B5C"}
    )
    assert params == {"session_id": "3f0c2a8e-5b7d-4c1e-9a6f-0d1e2f3a4b5c", "grace_s": 10}


SESSION = "3f0c2a8e-5b7d-4c1e-9a6f-0d1e2f3a4b5c"


@pytest.mark.parametrize(
    "text",
    ["\x00", "ok\x1b[201~more", "\x07", "\x7f", "\x9b2J", "\x0b"],
    ids=["nul", "escape", "bell", "delete", "c1-csi", "vertical-tab"],
)
def test_control_characters_in_typed_text_and_prompts_are_refused(text: str) -> None:
    with pytest.raises(ValidationError, match="control characters"):
        proto.validate_params(AgentActionKind.SEND_INPUT, {"session_id": SESSION, "text": text})
    with pytest.raises(ValidationError, match="control characters"):
        proto.validate_params(
            AgentActionKind.START_SESSION, {"mode": "headless", "cwd": "/w", "prompt": text}
        )


def test_tabs_and_line_breaks_are_text() -> None:
    text = "first\tline\r\nsecond line\n"
    params = {"session_id": SESSION, "text": text}
    assert proto.validate_params(AgentActionKind.SEND_INPUT, params)["text"] == text


@pytest.mark.parametrize(
    "params",
    [
        {"allowed_tools": ["-x"]},
        {"allowed_tools": ["--dangerously-skip-permissions"]},
        {"model": "-m"},
    ],
    ids=["tool-short-flag", "tool-long-flag", "model-flag"],
)
def test_nothing_that_claude_could_read_as_a_flag(params: dict[str, object]) -> None:
    start = {"mode": "headless", "cwd": "/w", "prompt": "x", **params}
    with pytest.raises(ValidationError):
        proto.validate_params(AgentActionKind.START_SESSION, start)


@pytest.mark.parametrize(
    "text",
    [
        frame("session_exited", {"session_id": SESSION, "exit_code": 0, "result_text": "a\x00"}),
        frame("action_result", {"action_id": SESSION, "ok": True, "result": {"x": "\x00"}}),
    ],
    ids=["exit-text", "result-value"],
)
def test_frames_with_nul_are_refused_before_anything_is_stored(text: str) -> None:
    with pytest.raises(proto.ProtocolError, match="NUL"):
        proto.decode(text, proto.AGENT_MESSAGES)


@pytest.mark.parametrize("cost", ["NaN", "Infinity", "-1"])
def test_a_cost_must_be_a_real_amount(cost: str) -> None:
    text = (
        '{"v":1,"type":"session_exited","id":"a","ts":"2026-11-28T12:00:00Z",'
        f'"data":{{"session_id":"{SESSION}","exit_code":0,"cost_usd":{cost}}}}}'
    )
    with pytest.raises(proto.ProtocolError):
        proto.decode(text, proto.AGENT_MESSAGES)


def test_a_close_reason_fits_a_close_frame() -> None:
    reason = proto.close_reason("ł" * 200)
    assert len(reason.encode()) <= proto.MAX_CLOSE_REASON_BYTES
    assert reason == "ł" * (proto.MAX_CLOSE_REASON_BYTES // 2)


@pytest.mark.parametrize(
    ("rule", "catch_all"),
    [
        ("Bash", True),
        ("Bash(*)", True),
        ("Bash( * )", True),
        ("Edit(:*)", True),
        ("*", True),
        ("mcp__*", True),
        ("PowerShell", True),
        ("Read", False),
        ("Bash(npm test *)", False),
        ("Edit(src/**)", False),
    ],
)
def test_catch_all_tool_rules_are_recognised(rule: str, catch_all: bool) -> None:
    assert proto.is_catch_all(rule) is catch_all


@pytest.mark.parametrize("cwd", ["/w/a\nb", "/w/\tx", "/w/\x1bx"], ids=["newline", "tab", "escape"])
def test_a_cwd_holds_no_control_characters(cwd: str) -> None:
    with pytest.raises(ValidationError, match="control characters"):
        proto.validate_params(
            AgentActionKind.START_SESSION, {"mode": "headless", "cwd": cwd, "prompt": "x"}
        )


@pytest.mark.parametrize(
    "text",
    [
        frame("heartbeat", {"managed_running": 0, "forged\nINFO line": 1}),
        frame("action_ack", {"action_id": "x\r\ny", "accepted": True}),
    ],
    ids=["field-name", "field-value"],
)
def test_protocol_errors_quote_what_the_agent_sent(text: str) -> None:
    """The message ends up in a log line: no raw line break may forge another."""
    with pytest.raises(proto.ProtocolError) as refused:
        proto.decode(text, proto.AGENT_MESSAGES)
    assert "\n" not in str(refused.value) and "\r" not in str(refused.value)
