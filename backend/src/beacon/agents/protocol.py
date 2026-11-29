"""The agent protocol, Beacon's side (version 1).

The same messages as ``agent/src/beacon_agent/protocol.py``, as Pydantic
models. Neither side can import the other (the agent runs on the
machines), so ``agent/protocol/examples/*.json`` are the contract: both
test suites validate every example and refuse every ``invalid/`` file
(``tests/test_agent_protocol.py`` here).

Every model refuses unknown fields: an action carries exactly the
parameters its kind defines, so nothing (an environment, a shell string)
can ride along with one. ``Strict*`` types refuse ``1`` for ``true`` and
``"5"`` for ``5``, as the agent does.
"""

import json
import re
import uuid
from datetime import UTC, datetime
from pathlib import PurePosixPath, PureWindowsPath
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    TypeAdapter,
    ValidationError,
    model_validator,
)

from beacon.domain.agents import AgentActionKind

PROTOCOL_VERSION = 1
PROTOCOLS = frozenset({1})
MAX_FRAME_BYTES = 64 * 1024
MAX_TEXT = 10_000
HEARTBEAT_SECONDS = 30

# WebSocket close codes after accept (PLAN-009 "Transport and auth").
CLOSE_GOING_AWAY = 1001
CLOSE_PROTOCOL_ERROR = 4400
CLOSE_REVOKED = 4401
CLOSE_DISABLED = 4403
CLOSE_SUPERSEDED = 4409
CLOSE_NO_COMMON_VERSION = 4426
# More messages than an agent ever needs to send (MAX_MESSAGES_PER_MINUTE).
CLOSE_TOO_MANY_MESSAGES = 4429
# A close frame's reason is at most 123 bytes of UTF-8.
MAX_CLOSE_REASON_BYTES = 123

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
# The only permission modes Beacon ever asks for; the agent refuses the
# rest too (bypassPermissions above all).
PermissionMode = Literal["default", "acceptEdits", "plan"]

# A tool rule ("Read", "Bash(npm test *)") or a model becomes one argv item
# after a flag that takes values; one starting with "-" would be read as
# another flag, so neither may.
TOOL_RULE = re.compile(r"[A-Za-z0-9_.*][A-Za-z0-9_.*\-]{0,99}(\([^\x00-\x1f\x7f]{0,180}\))?")
MODEL = r"^[A-Za-z0-9][A-Za-z0-9._\-\[\]]{0,99}$"
# Control characters a prompt or typed text may not hold: all but tab,
# newline and carriage return. NUL cannot be stored, and an escape character
# could end a terminal's bracketed paste early and turn the rest of the text
# into keystrokes. The agent refuses the same set.
# A path holds no control character at all, line breaks included.
PATH_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
# Tools whose bare name in a rule allows every use without a prompt.
SHELL_TOOLS = frozenset({"Bash", "PowerShell"})
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


class ProtocolError(ValueError):
    pass


def _uuid(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise ValueError("must be a UUID") from None


def _absolute(value: str) -> str:
    if PATH_CONTROL_CHARS.search(value):
        raise ValueError("must not contain control characters")
    # Absolute on either OS: Beacon does not care which platform the
    # machine runs; the agent resolves the path for real.
    if not (PurePosixPath(value).is_absolute() or PureWindowsPath(value).is_absolute()):
        raise ValueError("must be an absolute path")
    if "\x00" in value:
        raise ValueError("contains a NUL character")
    return value


def _no_control_chars(value: str) -> str:
    if CONTROL_CHARS.search(value):
        raise ValueError("must not contain control characters")
    return value


def is_catch_all(rule: str) -> bool:
    """Does this permission rule allow a tool without any limit: a bare
    shell tool (``Bash``), a specifier that is only wildcards (``Bash(*)``,
    ``Edit(:*)``) or a wildcard in the tool name?"""
    name, _, rest = rule.partition("(")
    if "*" in name:
        return True
    if not rest:
        return name in SHELL_TOOLS
    return rest.removesuffix(")").strip(" *:") == ""


def _tool_rule(value: str) -> str:
    if not TOOL_RULE.fullmatch(value):
        raise ValueError(f"{value!r} is not a permission rule")
    return value


# `Annotated[str, ...]` attaches checks to a plain type, so one definition
# serves every field that holds a UUID.
Uuid = Annotated[str, Field(max_length=36), AfterValidator(_uuid)]
Text = Annotated[str, Field(min_length=1, max_length=MAX_TEXT), AfterValidator(_no_control_chars)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- action parameters (server -> agent) ---------------------------------------------


class ListSessionsParams(Model):
    pass


class StartSessionParams(Model):
    mode: Mode
    cwd: Annotated[str, Field(min_length=1, max_length=4096), AfterValidator(_absolute)]
    prompt: Text | None = None
    permission_mode: PermissionMode = "default"
    allowed_tools: Annotated[
        list[Annotated[str, AfterValidator(_tool_rule)]], Field(max_length=50)
    ] = []
    model: Annotated[str, Field(pattern=MODEL)] | None = None
    name: Annotated[str, Field(pattern=r"^[A-Za-z0-9._\- ]{1,100}$")] | None = None

    @model_validator(mode="after")
    def headless_needs_a_prompt(self) -> Self:
        if self.mode == "headless" and self.prompt is None:
            raise ValueError("a headless session needs a prompt")
        return self


class SendInputParams(Model):
    session_id: Uuid
    text: Text
    submit: StrictBool = True


class StopSessionParams(Model):
    session_id: Uuid
    grace_s: Annotated[StrictInt, Field(ge=0, le=30)] = 10


PARAMS: dict[AgentActionKind, type[Model]] = {
    AgentActionKind.LIST_SESSIONS: ListSessionsParams,
    AgentActionKind.START_SESSION: StartSessionParams,
    AgentActionKind.SEND_INPUT: SendInputParams,
    AgentActionKind.STOP_SESSION: StopSessionParams,
}


def validate_params(kind: AgentActionKind, params: dict[str, Any]) -> dict[str, Any]:
    """The params as they will be sent: validated, defaults filled in."""
    return PARAMS[kind].model_validate(params).model_dump(mode="json", exclude_none=True)


class ActionData(Model):
    action_id: Uuid
    kind: AgentActionKind
    expires_at: AwareDatetime
    params: dict[str, Any]

    @model_validator(mode="after")
    def params_match_kind(self) -> Self:
        PARAMS[self.kind].model_validate(self.params)
        return self


class Welcome(Model):
    protocol: StrictInt
    machine: Annotated[str, Field(min_length=1, max_length=100)]
    heartbeat_s: Annotated[StrictInt, Field(ge=5, le=600)]


# --- agent -> server -------------------------------------------------------------------


class Capabilities(Model):
    headless: StrictBool
    interactive: StrictBool
    resume: StrictBool
    tmux: Annotated[str, Field(max_length=100)] | None = None
    claude: Annotated[str, Field(max_length=100)] | None = None
    permission_prompts: StrictBool | None = None


class Managed(Model):
    session_id: Uuid
    mode: Mode
    state: Literal["running", "exited"]
    cwd: Annotated[str, Field(max_length=4096)] | None = None
    pid: StrictInt | None = None
    started_at: AwareDatetime | None = None


class Hello(Model):
    agent_version: Annotated[str, Field(min_length=1, max_length=50)]
    protocols: Annotated[list[StrictInt], Field(min_length=1, max_length=20)]
    platform: Literal["darwin", "linux", "win32"]
    capabilities: Capabilities
    max_concurrent: Annotated[StrictInt, Field(ge=0, le=64)]
    managed: Annotated[list[Managed], Field(max_length=100)] = []
    orphan_on_restart: StrictBool = False


class Heartbeat(Model):
    managed_running: Annotated[StrictInt, Field(ge=0, le=1000)]


class ActionAck(Model):
    action_id: Uuid
    accepted: StrictBool


class ActionError(Model):
    code: ErrorCode
    message: Annotated[str, Field(max_length=2000)]


class ActionResult(Model):
    action_id: Uuid
    ok: StrictBool
    result: dict[str, Any] | None = None
    error: ActionError | None = None

    @model_validator(mode="after")
    def result_or_error(self) -> Self:
        if self.ok != (self.result is not None) or self.ok == (self.error is not None):
            raise ValueError("ok=true carries a result, ok=false an error")
        return self


class SessionExited(Model):
    session_id: Uuid
    exit_code: StrictInt | None
    result_text: Annotated[str, Field(max_length=4000)] | None = None
    cost_usd: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None
    is_error: StrictBool = False


AGENT_MESSAGES: dict[str, type[Model]] = {
    "hello": Hello,
    "heartbeat": Heartbeat,
    "action_ack": ActionAck,
    "action_result": ActionResult,
    "session_exited": SessionExited,
}
SERVER_MESSAGES: dict[str, type[Model]] = {"welcome": Welcome, "action": ActionData}


class Envelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    v: Annotated[StrictInt, Field(ge=1)]
    type: Annotated[str, Field(min_length=1, max_length=50)]
    id: Annotated[str, Field(min_length=1, max_length=100)]
    ts: AwareDatetime
    data: dict[str, Any]


_envelope: TypeAdapter[Envelope] = TypeAdapter(Envelope)


def decode(text: str, messages: dict[str, type[Model]]) -> tuple[Envelope, Model]:
    """One frame: its envelope and its data as the type's model. Raises
    ProtocolError for anything this side does not accept."""
    if len(text.encode()) > MAX_FRAME_BYTES:
        raise ProtocolError(f"frame is over {MAX_FRAME_BYTES} bytes")
    # Postgres cannot store NUL in text or JSONB; refuse it here, whole frame,
    # rather than fail later on one field. (Also refuses an escaped
    # backslash followed by "u0000": a false alarm no agent sends.)
    if "\x00" in text or "\\u0000" in text:
        raise ProtocolError("NUL characters are not part of the protocol")
    try:
        envelope = _envelope.validate_json(text)
    except ValidationError as exc:
        raise ProtocolError(f"bad envelope: {exc.errors()[0]['msg']}") from None
    model = messages.get(envelope.type)
    if model is None:
        raise ProtocolError(f"unknown message type {envelope.type!r}")
    try:
        return envelope, model.model_validate(envelope.data)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        raise ProtocolError(f"bad {envelope.type!r}: {where!r}: {first['msg']}") from None


def encode(kind: str, data: Model | dict[str, Any]) -> str:
    body = data.model_dump(mode="json", exclude_none=True) if isinstance(data, Model) else data
    frame = {
        "v": PROTOCOL_VERSION,
        "type": kind,
        "id": str(uuid.uuid4()),
        "ts": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "data": body,
    }
    text = json.dumps(frame, separators=(",", ":"), ensure_ascii=False)
    if len(text.encode()) > MAX_FRAME_BYTES:
        raise ProtocolError(f"{kind} frame is over {MAX_FRAME_BYTES} bytes")
    return text


def close_reason(text: str) -> str:
    """``text`` cut to fit a close frame (a longer reason makes the close fail)."""
    return text.encode()[:MAX_CLOSE_REASON_BYTES].decode("utf-8", "ignore")
