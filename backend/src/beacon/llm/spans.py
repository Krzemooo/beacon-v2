"""Reading one Phoenix span as an LLM call.

LiteLLM exports every model call as an OpenTelemetry span; Phoenix stores it
as ``{name, context: {trace_id, span_id}, start_time, end_time, status_code,
attributes: {...}}`` with a flat, dotted ``attributes`` map. This module is
the only place that knows those attribute names.

A span is data from outside Beacon, and its content is whatever a model or a
user wrote, so everything here is defensive: every attribute may be missing or
of the wrong type, a span that cannot be read at all gives ``None`` (the
caller skips it), and text is clipped before it goes anywhere.

The functions are pure (no I/O) so they are tested with plain dicts.
"""

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, Literal

CallStatus = Literal["ok", "error", "unknown"]

SPAN_ID_PATTERN: Final = r"[0-9a-f]{16}"
TRACE_ID_PATTERN: Final = r"[0-9a-f]{32}"
_SPAN_ID: Final = re.compile(SPAN_ID_PATTERN)
_TRACE_ID: Final = re.compile(TRACE_ID_PATTERN)

# One message of a call is cut at this many characters (the call detail
# says so with ``truncated``); a long prompt is mostly repeated history.
MAX_MESSAGE_CHARS: Final = 8_000
# Short fields (model names, a route, a caller) are cut much earlier.
MAX_FIELD_CHARS: Final = 200

# A call that ended for one of these reasons did not deliver what was asked
# for: the provider failed it, filtered it, or ran out of room mid-answer.
# Every other reason (stop, tool_calls, end_turn, ...) is a normal end.
ERROR_FINISH_REASONS: Final = frozenset({"error", "content_filter", "length"})

_INDEXED_MESSAGE: Final = re.compile(r"llm\.(input|output)_messages\.(\d{1,6})\.message\.(.+)")
_INDEXED_TOOL_CALL: Final = re.compile(
    r"tool_calls\.(\d{1,6})\.tool_call\.function\.(name|arguments)"
)
_INDEXED_CONTENT_PART: Final = re.compile(r"contents\.(\d{1,6})\.message_content\.text")


@dataclass(frozen=True, slots=True)
class Call:
    """Metadata of one LLM call; never the prompt or the answer."""

    span_id: str
    trace_id: str
    started_at: datetime
    duration_ms: int | None
    # What the client asked for (an alias such as "orchestrator") ...
    model: str | None
    # ... and the model id the provider actually served.
    upstream_model: str | None
    status: CallStatus
    finish_reason: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None
    # Who sent the request, as the proxy recorded it (an address).
    caller: str | None
    route: str | None
    # False when the server recorded no prompt/answer text.
    content_captured: bool
    # The Phoenix page of the trace; filled in by the client, which knows the
    # browse address and the project id.
    url: str | None = None


@dataclass(frozen=True, slots=True)
class Message:
    role: str
    text: str
    truncated: bool


@dataclass(frozen=True, slots=True)
class CallDetail:
    call: Call
    input: list[Message]
    output: list[Message]


# --- one span -> Call ------------------------------------------------------------


def parse_call(span: object) -> Call | None:
    """The call a span describes, or None if it is not a readable span."""
    if not isinstance(span, dict):
        return None
    context = span.get("context")
    if not isinstance(context, dict):
        return None
    span_id, trace_id = context.get("span_id"), context.get("trace_id")
    if not (isinstance(span_id, str) and _SPAN_ID.fullmatch(span_id)):
        return None
    if not (isinstance(trace_id, str) and _TRACE_ID.fullmatch(trace_id)):
        return None
    started_at = _when(span.get("start_time"))
    if started_at is None:
        return None
    attrs = span.get("attributes")
    if not isinstance(attrs, dict):
        attrs = {}
    finish_reason = _finish_reason(attrs)
    return Call(
        span_id=span_id,
        trace_id=trace_id,
        started_at=started_at,
        duration_ms=_duration_ms(started_at, _when(span.get("end_time"))),
        model=_text(attrs, "gen_ai.request.model", "llm.model_name") or _model_from_name(span),
        upstream_model=_text(attrs, "litellm.provider.model"),
        status=_status(span.get("status_code"), finish_reason),
        finish_reason=finish_reason,
        prompt_tokens=_count(attrs, "gen_ai.usage.input_tokens", "llm.token_count.prompt"),
        completion_tokens=_count(attrs, "gen_ai.usage.output_tokens", "llm.token_count.completion"),
        total_tokens=_count(attrs, "gen_ai.usage.total_tokens", "llm.token_count.total"),
        caller=_text(attrs, "metadata.requester_ip_address"),
        route=_text(attrs, "litellm.request.route"),
        content_captured=_has_content(attrs),
    )


def parse_detail(span: object) -> CallDetail | None:
    """``parse_call`` plus the clipped input and output messages."""
    call = parse_call(span)
    if call is None or not isinstance(span, dict):
        return None
    attrs = span.get("attributes")
    if not isinstance(attrs, dict):
        return CallDetail(call, [], [])
    return CallDetail(call, _messages(attrs, "input"), _messages(attrs, "output"))


def _when(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    # A timestamp without an offset is read as UTC, never as local time.
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _duration_ms(start: datetime, end: datetime | None) -> int | None:
    if end is None or end < start:
        return None
    return round((end - start).total_seconds() * 1000)


def _text(attrs: dict[str, Any], *keys: str) -> str | None:
    """The first non-blank string among ``keys``, clipped."""
    for key in keys:
        value = attrs.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:MAX_FIELD_CHARS]
    return None


def _count(attrs: dict[str, Any], *keys: str) -> int | None:
    """The first non-negative whole number among ``keys``."""
    for key in keys:
        value = attrs.get(key)
        # bool is an int subclass in Python: True must not count as 1 token.
        if isinstance(value, bool):
            continue
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        if isinstance(value, int) and value >= 0:
            return value
    return None


def _model_from_name(span: dict[str, Any]) -> str | None:
    """The span is named ``chat <model>``; used when no attribute says."""
    name = span.get("name")
    if isinstance(name, str) and name.startswith("chat "):
        return name[len("chat ") :].strip()[:MAX_FIELD_CHARS] or None
    return None


def _finish_reason(attrs: dict[str, Any]) -> str | None:
    direct = _text(attrs, "llm.finish_reason")
    if direct is not None:
        return direct
    reasons = attrs.get("gen_ai.response.finish_reasons")
    if isinstance(reasons, str):
        return reasons.strip()[:MAX_FIELD_CHARS] or None
    if isinstance(reasons, list):
        for reason in reasons:
            if isinstance(reason, str) and reason.strip():
                return reason.strip()[:MAX_FIELD_CHARS]
    return None


def _status(status_code: object, finish_reason: str | None) -> CallStatus:
    code = status_code.upper() if isinstance(status_code, str) else ""
    if code == "ERROR" or finish_reason in ERROR_FINISH_REASONS:
        return "error"
    # LiteLLM leaves the OpenTelemetry status UNSET on success, so a finish
    # reason is the better sign of a call that went through.
    if code == "OK" or finish_reason is not None:
        return "ok"
    return "unknown"


def _has_content(attrs: dict[str, Any]) -> bool:
    for key, value in attrs.items():
        if key.startswith(("llm.input_messages.", "llm.output_messages.")):
            return True
        if key in ("gen_ai.input.messages", "gen_ai.output.messages") and value:
            return True
    return False


# --- one span -> messages --------------------------------------------------------


def _messages(attrs: dict[str, Any], side: Literal["input", "output"]) -> list[Message]:
    """Messages of one side: the indexed attributes, else the JSON string."""
    indexed = _indexed_messages(attrs, side)
    if indexed:
        return indexed
    return _json_messages(attrs.get(f"gen_ai.{side}.messages"))


def _indexed_messages(attrs: dict[str, Any], side: str) -> list[Message]:
    """``llm.<side>_messages.<i>.message.<field>`` attributes, in index order."""
    by_index: dict[int, dict[str, Any]] = {}
    for key, value in attrs.items():
        found = _INDEXED_MESSAGE.fullmatch(key)
        if found and found.group(1) == side:
            by_index.setdefault(int(found.group(2)), {})[found.group(3)] = value
    messages = (_indexed_message(fields) for _, fields in sorted(by_index.items()))
    return [message for message in messages if message is not None]


def _indexed_message(fields: dict[str, Any]) -> Message | None:
    content = fields.get("content")
    if not isinstance(content, str):
        parts = sorted(
            (int(found.group(1)), value)
            for key, value in fields.items()
            if (found := _INDEXED_CONTENT_PART.fullmatch(key)) and isinstance(value, str)
        )
        content = "\n".join(value for _, value in parts)
    calls: dict[int, dict[str, str]] = {}
    for key, value in fields.items():
        found = _INDEXED_TOOL_CALL.fullmatch(key)
        if found and isinstance(value, str):
            calls.setdefault(int(found.group(1)), {})[found.group(2)] = value
    tool_lines = [_tool_line(c.get("name"), c.get("arguments")) for _, c in sorted(calls.items())]
    return _render(fields.get("role"), content, tool_lines)


def _json_messages(value: object) -> list[Message]:
    """``gen_ai.<side>.messages``: a JSON list of OpenAI-style messages."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    if not isinstance(value, list):
        return []
    messages = (_json_message(item) for item in value)
    return [message for message in messages if message is not None]


def _json_message(item: object) -> Message | None:
    if not isinstance(item, dict):
        return None
    tool_lines = _json_tool_lines(item.get("tool_calls"))
    return _render(item.get("role"), _content_text(item.get("content")), tool_lines)


def _json_tool_lines(calls: object) -> list[str]:
    """``name(arguments)`` per tool call; the OpenAI shape nests both under
    ``function``, some exporters put them on the call itself."""
    lines = []
    for call in calls if isinstance(calls, list) else []:
        if not isinstance(call, dict):
            continue
        function = call.get("function")
        source = function if isinstance(function, dict) else call
        lines.append(_tool_line(source.get("name"), source.get("arguments")))
    return lines


def _content_text(content: object) -> str:
    """A message's content as text: a string, or a list of typed parts."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    lines = []
    for part in content:
        if isinstance(part, str):
            lines.append(part)
        elif isinstance(part, dict):
            text = part.get("text")
            # A part that is not text (an image, audio) is named, not dumped.
            lines.append(text if isinstance(text, str) else f"[{part.get('type', 'part')}]")
    return "\n".join(lines)


def _tool_line(name: object, arguments: object) -> str:
    """``name(arguments)``: how a tool call reads in a transcript."""
    if arguments is None:
        arguments = ""
    elif not isinstance(arguments, str):
        arguments = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"), default=str)
    return f"{name if isinstance(name, str) else '?'}({arguments})"


def _render(role: object, content: str, tool_lines: list[str]) -> Message | None:
    text = "\n".join(line for line in [content, *tool_lines] if line)
    role_text = role.strip()[:MAX_FIELD_CHARS] if isinstance(role, str) else ""
    if not role_text and not text:
        return None
    return Message(
        role=role_text or "unknown",
        text=text[:MAX_MESSAGE_CHARS],
        truncated=len(text) > MAX_MESSAGE_CHARS,
    )
