"""The wire protocol between ``beacon-agent`` and Beacon (version 1).

Every frame is one JSON text message, at most 64 KiB, in one envelope:

    {"v": 1, "type": "...", "id": "<uuid4>", "ts": "<UTC ISO>", "data": {...}}

``agent/protocol/examples/*.json`` are the contract: this module and
Beacon's ``beacon/agents/protocol.py`` both validate every example (and
both refuse every file in ``agent/protocol/invalid/``). The agent cannot
import Beacon's code (they run on different machines), so the shared
fixtures are what keeps the two sides in step.

The action set is **closed**: four kinds, each with a fixed set of
parameters. Anything else (an unknown kind, an extra parameter, a
permission mode that skips prompts) is refused here, before any code that
could act on it runs, whatever the server sent.

No pydantic on purpose: the agent installs as two pure-Python wheels (this
package and ``websockets``). Validation is hand-written instead, with
``dataclasses`` for the parsed values.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any, Literal, get_args

PROTOCOL_VERSION = 1
# The versions this agent speaks; `hello` sends them, `welcome` picks one.
PROTOCOLS = (1,)
MAX_FRAME_BYTES = 64 * 1024
MAX_TEXT = 10_000
MAX_PATH = 4096
MAX_TOOLS = 50
MAX_GRACE_S = 30
RESULT_TEXT_LIMIT = 4000

# `Literal[...]` lists the exact strings a value may be; `get_args` turns the
# type back into a tuple at run time, so the list exists only once.
AgentMessage = Literal["hello", "heartbeat", "action_ack", "action_result", "session_exited"]
ServerMessage = Literal["welcome", "action"]
ActionKind = Literal["list_sessions", "start_session", "send_input", "stop_session"]
ErrorCode = Literal[
    "unsupported",
    "invalid_params",
    "not_found",
    "not_managed",
    "busy",
    "cwd_not_allowed",
    "limit_reached",
    "expired",
    "claude_missing",
    "tmux_missing",
    "spawn_failed",
    "internal",
]
Mode = Literal["headless", "interactive"]

AGENT_MESSAGES: frozenset[str] = frozenset(get_args(AgentMessage))
SERVER_MESSAGES: frozenset[str] = frozenset(get_args(ServerMessage))
ACTION_KINDS: frozenset[str] = frozenset(get_args(ActionKind))
ERROR_CODES: frozenset[str] = frozenset(get_args(ErrorCode))
MODES: frozenset[str] = frozenset(get_args(Mode))
# The only permission modes a Beacon-started session may use. Every other
# one, `bypassPermissions` above all, is refused: a session nobody watches
# must not run tools without the user's rules.
PERMISSION_MODES = frozenset({"default", "acceptEdits", "plan"})

# Permission-rule syntax: a tool name, optionally with a specifier in
# parentheses ("Bash(npm test *)", "mcp__server__tool"). No control
# characters: each rule becomes one argv item, never shell text. Neither a
# rule nor a model may start with "-": claude would read it as another flag.
TOOL_RULE = re.compile(r"[A-Za-z0-9_.*][A-Za-z0-9_.*\-]{0,99}(\([^\x00-\x1f\x7f]{0,180}\))?")
MODEL_ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-\[\]]{0,99}")
# Control characters a prompt or typed text may not hold: all but tab,
# newline and carriage return. An escape character could end a terminal's
# bracketed paste early and turn the rest of the text into keystrokes.
# A path holds no control character at all, line breaks included.
PATH_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
SESSION_NAME = re.compile(r"[A-Za-z0-9._\- ]{1,100}")


class ProtocolError(ValueError):
    """A frame or a field this protocol does not allow. ``code`` is one of
    ``ERROR_CODES`` when the problem is with an action's parameters."""

    def __init__(self, message: str, code: ErrorCode = "invalid_params") -> None:
        super().__init__(message)
        self.code: ErrorCode = code


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def parse_ts(value: Any, name: str = "ts") -> datetime:
    if not isinstance(value, str):
        raise ProtocolError(f"{name} must be an ISO timestamp")
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ProtocolError(f"{name} is not an ISO timestamp: {value!r}") from None
    if moment.tzinfo is None:
        raise ProtocolError(f"{name} has no time zone")
    return moment


# --- the envelope -------------------------------------------------------------------


@dataclass(frozen=True)
class Envelope:
    v: int
    type: str
    id: str
    ts: datetime
    data: dict[str, Any]


def encode(kind: str, data: dict[str, Any], *, msg_id: str | None = None) -> str:
    """One frame, ready to send."""
    frame = {
        "v": PROTOCOL_VERSION,
        "type": kind,
        "id": msg_id or str(uuid.uuid4()),
        "ts": iso(utcnow()),
        "data": data,
    }
    text = json.dumps(frame, separators=(",", ":"), ensure_ascii=False)
    if len(text.encode()) > MAX_FRAME_BYTES:
        raise ProtocolError(f"{kind} frame is over {MAX_FRAME_BYTES} bytes")
    return text


def decode(text: str | bytes) -> Envelope:
    """Parse one frame's envelope (not its data; see ``validate``)."""
    if isinstance(text, bytes):
        raise ProtocolError("frames are text, not binary")
    if len(text.encode()) > MAX_FRAME_BYTES:
        raise ProtocolError(f"frame is over {MAX_FRAME_BYTES} bytes")
    try:
        raw = json.loads(text)
    except ValueError:
        raise ProtocolError("frame is not JSON") from None
    if not isinstance(raw, dict):
        raise ProtocolError("frame is not a JSON object")
    v, kind, msg_id, data = raw.get("v"), raw.get("type"), raw.get("id"), raw.get("data")
    # `type(v) is not int` rather than isinstance: True is an int in Python.
    if type(v) is not int or v < 1:
        raise ProtocolError("v must be a positive integer")
    if not isinstance(kind, str) or not kind:
        raise ProtocolError("type must be a string")
    if not isinstance(msg_id, str) or not 1 <= len(msg_id) <= 100:
        raise ProtocolError("id must be a short string")
    if not isinstance(data, dict):
        raise ProtocolError("data must be an object")
    return Envelope(v=v, type=kind, id=msg_id, ts=parse_ts(raw.get("ts")), data=data)


# --- small field checks ----------------------------------------------------------------


def _keys(data: dict[str, Any], required: set[str], optional: set[str], what: str) -> None:
    missing = required - data.keys()
    if missing:
        raise ProtocolError(f"{what}: missing {', '.join(sorted(missing))}")
    extra = data.keys() - required - optional
    if extra:
        raise ProtocolError(f"{what}: unknown field(s) {', '.join(sorted(extra))}")


def _str(value: Any, name: str, *, max_len: int, min_len: int = 1) -> str:
    if not isinstance(value, str) or not min_len <= len(value) <= max_len:
        raise ProtocolError(f"{name} must be a string of {min_len}-{max_len} characters")
    if "\x00" in value:
        raise ProtocolError(f"{name} contains a NUL character")
    return value


def _opt_str(value: Any, name: str, *, max_len: int) -> str | None:
    return None if value is None else _str(value, name, max_len=max_len)


def _text(value: Any, name: str) -> str:
    """A prompt or text typed into a session."""
    text = _str(value, name, max_len=MAX_TEXT)
    if CONTROL_CHARS.search(text):
        raise ProtocolError(f"{name} contains control characters")
    return text


def clean_text(text: str) -> str:
    """Session output reported to Beacon, without control characters."""
    return CONTROL_CHARS.sub("", text)


def _int(value: Any, name: str, *, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ProtocolError(f"{name} must be an integer {low}-{high}")
    return value


def _bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ProtocolError(f"{name} must be true or false")
    return value


def _uuid(value: Any, name: str) -> str:
    text = _str(value, name, max_len=36)
    try:
        return str(uuid.UUID(text))
    except ValueError:
        raise ProtocolError(f"{name} must be a UUID") from None


def is_absolute(path: str) -> bool:
    """Absolute on either kind of OS: the server checks this without
    knowing the machine's platform; the agent resolves it for real."""
    return PurePosixPath(path).is_absolute() or PureWindowsPath(path).is_absolute()


# --- action parameters ----------------------------------------------------------------


@dataclass(frozen=True)
class ListSessions:
    kind: Literal["list_sessions"] = "list_sessions"


@dataclass(frozen=True)
class StartSession:
    mode: Mode
    cwd: str
    prompt: str | None = None
    permission_mode: str = "default"
    allowed_tools: tuple[str, ...] = ()
    model: str | None = None
    name: str | None = None
    kind: Literal["start_session"] = "start_session"


@dataclass(frozen=True)
class SendInput:
    session_id: str
    text: str
    submit: bool = True
    kind: Literal["send_input"] = "send_input"


@dataclass(frozen=True)
class StopSession:
    session_id: str
    grace_s: int = 10
    kind: Literal["stop_session"] = "stop_session"


# A hand-written discriminated union: one of these, told apart by `kind`.
Params = ListSessions | StartSession | SendInput | StopSession


def parse_params(kind: str, params: Any) -> Params:
    if kind not in ACTION_KINDS:
        raise ProtocolError(f"unknown action kind {kind!r}", code="unsupported")
    if not isinstance(params, dict):
        raise ProtocolError("params must be an object")
    if kind == "list_sessions":
        _keys(params, set(), set(), kind)
        return ListSessions()
    if kind == "start_session":
        _keys(
            params,
            {"mode", "cwd"},
            {"prompt", "permission_mode", "allowed_tools", "model", "name"},
            kind,
        )
        mode = params["mode"]
        if mode not in MODES:
            raise ProtocolError(f"mode must be one of {sorted(MODES)}")
        cwd = _str(params["cwd"], "cwd", max_len=MAX_PATH)
        if PATH_CONTROL_CHARS.search(cwd):
            raise ProtocolError("cwd contains control characters")
        if not is_absolute(cwd):
            raise ProtocolError("cwd must be an absolute path")
        prompt = None if params.get("prompt") is None else _text(params["prompt"], "prompt")
        if mode == "headless" and prompt is None:
            raise ProtocolError("a headless session needs a prompt")
        permission_mode = params.get("permission_mode", "default")
        if permission_mode not in PERMISSION_MODES:
            raise ProtocolError(
                f"permission mode {permission_mode!r} is refused; "
                f"allowed: {', '.join(sorted(PERMISSION_MODES))}"
            )
        tools_raw = params.get("allowed_tools", [])
        if not isinstance(tools_raw, list) or len(tools_raw) > MAX_TOOLS:
            raise ProtocolError(f"allowed_tools must be a list of at most {MAX_TOOLS} rules")
        tools = []
        for rule in tools_raw:
            if not isinstance(rule, str) or not TOOL_RULE.fullmatch(rule):
                raise ProtocolError(f"allowed_tools: {rule!r} is not a permission rule")
            tools.append(rule)
        model = params.get("model")
        if model is not None and (not isinstance(model, str) or not MODEL_ALIAS.fullmatch(model)):
            raise ProtocolError("model must be a model alias or name")
        name = params.get("name")
        if name is not None and (not isinstance(name, str) or not SESSION_NAME.fullmatch(name)):
            raise ProtocolError("name may hold letters, digits, spaces and ._-")
        return StartSession(
            mode=mode,
            cwd=cwd,
            prompt=prompt,
            permission_mode=permission_mode,
            allowed_tools=tuple(tools),
            model=model,
            name=name,
        )
    if kind == "send_input":
        _keys(params, {"session_id", "text"}, {"submit"}, kind)
        return SendInput(
            session_id=_uuid(params["session_id"], "session_id"),
            text=_text(params["text"], "text"),
            submit=_bool(params.get("submit", True), "submit"),
        )
    _keys(params, {"session_id"}, {"grace_s"}, kind)
    return StopSession(
        session_id=_uuid(params["session_id"], "session_id"),
        grace_s=_int(params.get("grace_s", 10), "grace_s", low=0, high=MAX_GRACE_S),
    )


@dataclass(frozen=True)
class Action:
    action_id: str
    kind: str
    expires_at: datetime
    params: Params = field(repr=False)


def parse_action(data: dict[str, Any]) -> Action:
    """An ``action`` frame's data. Raises ProtocolError; when the action id
    itself was readable, ``action_id_of`` still lets the caller answer it."""
    _keys(data, {"action_id", "kind", "expires_at", "params"}, set(), "action")
    action_id = _uuid(data["action_id"], "action_id")
    kind = data["kind"]
    if not isinstance(kind, str):
        raise ProtocolError("kind must be a string", code="unsupported")
    return Action(
        action_id=action_id,
        kind=kind,
        expires_at=parse_ts(data["expires_at"], "expires_at"),
        params=parse_params(kind, data["params"]),
    )


def action_id_of(data: dict[str, Any]) -> str | None:
    """The action id of a malformed action, if it has a valid one."""
    try:
        return _uuid(data.get("action_id"), "action_id")
    except ProtocolError:
        return None


# --- the other messages -----------------------------------------------------------------


def _error(value: Any) -> None:
    if not isinstance(value, dict):
        raise ProtocolError("error must be an object")
    _keys(value, {"code", "message"}, set(), "error")
    if value["code"] not in ERROR_CODES:
        raise ProtocolError(f"unknown error code {value['code']!r}")
    _str(value["message"], "error.message", max_len=2000, min_len=0)


def _managed(value: Any) -> None:
    if not isinstance(value, list) or len(value) > 100:
        raise ProtocolError("managed must be a list")
    for item in value:
        if not isinstance(item, dict):
            raise ProtocolError("managed items must be objects")
        _keys(item, {"session_id", "mode", "state"}, {"cwd", "pid", "started_at"}, "managed")
        _uuid(item["session_id"], "session_id")
        if item["mode"] not in MODES:
            raise ProtocolError("managed mode is unknown")
        if item["state"] not in ("running", "exited"):
            raise ProtocolError("managed state is running or exited")


def _hello(data: dict[str, Any]) -> None:
    _keys(
        data,
        {"agent_version", "protocols", "platform", "capabilities", "max_concurrent"},
        {"managed", "orphan_on_restart"},
        "hello",
    )
    _str(data["agent_version"], "agent_version", max_len=50)
    protocols = data["protocols"]
    if (
        not isinstance(protocols, list)
        or not protocols
        or not all(type(p) is int for p in protocols)
    ):
        raise ProtocolError("protocols must be a non-empty list of integers")
    if data["platform"] not in ("darwin", "linux", "win32"):
        raise ProtocolError("platform must be darwin, linux or win32")
    caps = data["capabilities"]
    if not isinstance(caps, dict):
        raise ProtocolError("capabilities must be an object")
    _keys(
        caps,
        {"headless", "interactive", "resume"},
        {"tmux", "claude", "permission_prompts"},
        "capabilities",
    )
    for flag in ("headless", "interactive", "resume"):
        _bool(caps[flag], flag)
    for name in ("tmux", "claude"):
        _opt_str(caps.get(name), name, max_len=100)
    if "permission_prompts" in caps:
        _bool(caps["permission_prompts"], "permission_prompts")
    _int(data["max_concurrent"], "max_concurrent", low=0, high=64)
    if "managed" in data:
        _managed(data["managed"])
    if "orphan_on_restart" in data:
        _bool(data["orphan_on_restart"], "orphan_on_restart")


def _heartbeat(data: dict[str, Any]) -> None:
    _keys(data, {"managed_running"}, set(), "heartbeat")
    _int(data["managed_running"], "managed_running", low=0, high=1000)


def _ack(data: dict[str, Any]) -> None:
    _keys(data, {"action_id", "accepted"}, set(), "action_ack")
    _uuid(data["action_id"], "action_id")
    _bool(data["accepted"], "accepted")


def _result(data: dict[str, Any]) -> None:
    _uuid(data.get("action_id"), "action_id")
    ok = _bool(data.get("ok"), "ok")
    if ok:
        _keys(data, {"action_id", "ok", "result"}, set(), "action_result")
        if not isinstance(data["result"], dict):
            raise ProtocolError("result must be an object")
    else:
        _keys(data, {"action_id", "ok", "error"}, set(), "action_result")
        _error(data["error"])


def _exited(data: dict[str, Any]) -> None:
    _keys(data, {"session_id", "exit_code"}, {"result_text", "cost_usd", "is_error"}, "exited")
    _uuid(data["session_id"], "session_id")
    if data["exit_code"] is not None:
        _int(data["exit_code"], "exit_code", low=-(2**31), high=2**31)
    if data.get("result_text") is not None:
        _str(data["result_text"], "result_text", max_len=RESULT_TEXT_LIMIT, min_len=0)
    cost = data.get("cost_usd")
    if cost is not None and (isinstance(cost, bool) or not isinstance(cost, (int, float))):
        raise ProtocolError("cost_usd must be a number")
    if "is_error" in data:
        _bool(data["is_error"], "is_error")


def _welcome(data: dict[str, Any]) -> None:
    _keys(data, {"protocol", "machine", "heartbeat_s"}, set(), "welcome")
    _int(data["protocol"], "protocol", low=1, high=1000)
    _str(data["machine"], "machine", max_len=100)
    _int(data["heartbeat_s"], "heartbeat_s", low=5, high=600)


VALIDATORS = {
    "hello": _hello,
    "heartbeat": _heartbeat,
    "action_ack": _ack,
    "action_result": _result,
    "session_exited": _exited,
    "welcome": _welcome,
    "action": parse_action,
}


def validate(envelope: Envelope) -> None:
    """Check a frame's data against its type; raises ProtocolError."""
    check = VALIDATORS.get(envelope.type)
    if check is None:
        raise ProtocolError(f"unknown message type {envelope.type!r}", code="unsupported")
    check(envelope.data)


def result_ok(action_id: str, result: dict[str, Any]) -> dict[str, Any]:
    return {"action_id": action_id, "ok": True, "result": result}


def result_error(action_id: str, code: ErrorCode, message: str) -> dict[str, Any]:
    return {"action_id": action_id, "ok": False, "error": {"code": code, "message": message[:2000]}}


def sendable_result(result: dict[str, Any]) -> dict[str, Any]:
    """``result`` if its frame fits in MAX_FRAME_BYTES, else an error saying
    so: a frame that cannot be sent would leave the action without an answer."""
    try:
        encode("action_result", result)
    except ProtocolError:
        return result_error(result["action_id"], "internal", "the result is too large to send")
    return result
