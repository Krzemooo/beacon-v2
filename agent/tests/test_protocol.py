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
