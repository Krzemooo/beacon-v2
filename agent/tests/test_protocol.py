"""The protocol fixtures are the contract (PLAN-004 §2.10): every example
must validate and round-trip, every invalid one must be refused. Beacon's
own suite loads the same files (backend/tests/test_agent_protocol.py)."""

import json
from pathlib import Path

import pytest

from beacon_agent import protocol
from beacon_agent.protocol import ProtocolError

PROTOCOL_DIR = Path(__file__).resolve().parents[1] / "protocol"
EXAMPLES = sorted((PROTOCOL_DIR / "examples").glob("*.json"))
INVALID = sorted((PROTOCOL_DIR / "invalid").glob("*.json"))


def test_there_are_fixtures() -> None:
    assert len(EXAMPLES) >= 10 and len(INVALID) >= 5


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.stem)
def test_every_example_is_valid(path: Path) -> None:
    text = path.read_text()
    envelope = protocol.decode(text)
    protocol.validate(envelope)


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.stem)
def test_every_example_round_trips(path: Path) -> None:
    original = json.loads(path.read_text())
    text = protocol.encode(original["type"], original["data"], msg_id=original["id"])
    again = protocol.decode(text)
    protocol.validate(again)
    assert again.type == original["type"]
    assert again.data == original["data"]


@pytest.mark.parametrize("path", INVALID, ids=lambda p: p.stem)
def test_every_invalid_example_is_refused(path: Path) -> None:
    with pytest.raises(ProtocolError):
        protocol.validate(protocol.decode(path.read_text()))


def test_unknown_type_and_kind_are_unsupported() -> None:
    unknown_type = (PROTOCOL_DIR / "invalid" / "unknown_type.json").read_text()
    with pytest.raises(ProtocolError) as caught:
        protocol.validate(protocol.decode(unknown_type))
    assert caught.value.code == "unsupported"
    unknown_kind = json.loads((PROTOCOL_DIR / "invalid" / "unknown_kind.json").read_text())
    with pytest.raises(ProtocolError) as caught:
        protocol.parse_action(unknown_kind["data"])
    assert caught.value.code == "unsupported"
    # The id is still readable, so the agent can answer it.
    assert protocol.action_id_of(unknown_kind["data"]) == unknown_kind["data"]["action_id"]


def test_parsed_start_session() -> None:
    raw = json.loads((PROTOCOL_DIR / "examples" / "action_start_session.json").read_text())
    action = protocol.parse_action(raw["data"])
    assert isinstance(action.params, protocol.StartSession)
    assert action.params.permission_mode == "acceptEdits"
    assert action.params.allowed_tools == ("Read", "Edit", "Bash(npm test *)")


@pytest.mark.parametrize("mode", ["bypassPermissions", "dontAsk", "auto", "", None, 1])
def test_only_three_permission_modes(mode: object) -> None:
    params = {"mode": "headless", "cwd": "/w", "prompt": "x", "permission_mode": mode}
    with pytest.raises(ProtocolError):
        protocol.parse_params("start_session", params)


def test_frame_size_cap() -> None:
    big = {"managed_running": 0, "pad": "x" * protocol.MAX_FRAME_BYTES}
    with pytest.raises(ProtocolError):
        protocol.encode("heartbeat", big)
    frame = json.dumps(
        {
            "v": 1,
            "type": "heartbeat",
            "id": "a",
            "ts": "2026-01-01T00:00:00Z",
            "data": {"pad": "x" * protocol.MAX_FRAME_BYTES},
        }
    )
    with pytest.raises(ProtocolError):
        protocol.decode(frame)


def test_text_caps() -> None:
    session = "3f0c2a8e-5b7d-4c1e-9a6f-0d1e2f3a4b5c"
    protocol.parse_params("send_input", {"session_id": session, "text": "x" * protocol.MAX_TEXT})
    with pytest.raises(ProtocolError):
        protocol.parse_params(
            "send_input", {"session_id": session, "text": "x" * (protocol.MAX_TEXT + 1)}
        )


@pytest.mark.parametrize(
    "frame",
    [
        "[]",
        "not json",
        '{"v": true, "type": "heartbeat", "id": "a", "ts": "2026-01-01T00:00:00Z", "data": {}}',
        '{"v": 1, "type": "heartbeat", "id": "a", "ts": "2026-01-01T00:00:00", "data": {}}',
        '{"v": 1, "type": "heartbeat", "id": "a", "ts": "2026-01-01T00:00:00Z", "data": []}',
    ],
)
def test_bad_envelopes(frame: str) -> None:
    with pytest.raises(ProtocolError):
        protocol.decode(frame)


def test_binary_frames_are_refused() -> None:
    with pytest.raises(ProtocolError):
        protocol.decode(b"{}")


@pytest.mark.parametrize("cwd", ["/home/u", "C:\\Users\\u\\src", "\\\\server\\share\\x"])
def test_absolute_paths_of_either_os(cwd: str) -> None:
    assert protocol.is_absolute(cwd)


@pytest.mark.parametrize(
    "text",
    ["\x00", "ok\x1b[201~more", "\x07", "\x7f", "\x9b2J", "\x0b"],
    ids=["nul", "escape", "bell", "delete", "c1-csi", "vertical-tab"],
)
def test_control_characters_in_typed_text_and_prompts_are_refused(text: str) -> None:
    session = "3f0c2a8e-5b7d-4c1e-9a6f-0d1e2f3a4b5c"
    with pytest.raises(ProtocolError, match="control characters|NUL"):
        protocol.parse_params("send_input", {"session_id": session, "text": text})
    with pytest.raises(ProtocolError, match="control characters|NUL"):
        protocol.parse_params("start_session", {"mode": "headless", "cwd": "/w", "prompt": text})


def test_tabs_and_line_breaks_are_text() -> None:
    session = "3f0c2a8e-5b7d-4c1e-9a6f-0d1e2f3a4b5c"
    text = "first\tline\r\nsecond line\n"
    params = protocol.parse_params("send_input", {"session_id": session, "text": text})
    assert isinstance(params, protocol.SendInput) and params.text == text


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
    with pytest.raises(ProtocolError):
        protocol.parse_params(
            "start_session", {"mode": "headless", "cwd": "/w", "prompt": "x", **params}
        )


def test_a_result_too_large_to_send_becomes_an_error() -> None:
    action_id = "4d5e6f7a-8b9c-4d0e-8f1a-2b3c4d5e6f70"
    big = protocol.result_ok(action_id, {"sessions": ["x" * protocol.MAX_FRAME_BYTES]})
    small = protocol.result_ok(action_id, {"sessions": []})

    assert protocol.sendable_result(small) == small
    assert protocol.sendable_result(big) == protocol.result_error(
        action_id, "internal", "the result is too large to send"
    )


@pytest.mark.parametrize("cwd", ["/w/a\nb", "/w/\tx", "/w/\x1bx"], ids=["newline", "tab", "escape"])
def test_a_cwd_holds_no_control_characters(cwd: str) -> None:
    with pytest.raises(ProtocolError, match="control characters"):
        protocol.parse_params("start_session", {"mode": "headless", "cwd": cwd, "prompt": "x"})
