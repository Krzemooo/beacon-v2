"""Reading a Phoenix span as an LLM call: pure, no server and no database."""

import json
from typing import Any

import pytest

from beacon.llm import spans
from beacon.llm.spans import MAX_MESSAGE_CHARS, CallStatus
from tests.fakes.fake_phoenix import llm_span, span_id, trace_id


def test_a_span_becomes_a_call() -> None:
    call = spans.parse_call(llm_span(7))

    assert call is not None
    assert call.span_id == span_id(7)
    assert call.trace_id == trace_id(7)
    assert call.started_at.isoformat() == "2026-01-01T10:00:07.500000+00:00"
    assert call.duration_ms == 250
    assert call.model == "orchestrator"
    assert call.upstream_model == "openai/example-model-q4"
    assert (call.prompt_tokens, call.completion_tokens, call.total_tokens) == (27, 5, 32)
    assert call.finish_reason == "stop"
    assert call.status == "ok"
    assert call.caller == "192.0.2.7"
    assert call.route == "/v1/chat/completions"
    assert call.content_captured is True
    assert call.url is None


@pytest.mark.parametrize(
    ("status_code", "finish_reason", "expected"),
    [
        pytest.param("UNSET", "stop", "ok", id="stop"),
        pytest.param("UNSET", "tool_calls", "ok", id="tool-calls"),
        pytest.param("OK", None, "ok", id="status-ok"),
        pytest.param("ERROR", "stop", "error", id="status-error-wins"),
        pytest.param("error", None, "error", id="status-lowercase"),
        pytest.param("UNSET", "error", "error", id="finish-error"),
        pytest.param("UNSET", "content_filter", "error", id="filtered"),
        pytest.param("UNSET", "length", "error", id="cut-off"),
        pytest.param("UNSET", None, "unknown", id="nothing-known"),
        pytest.param(None, None, "unknown", id="no-status-at-all"),
    ],
)
def test_status_comes_from_the_span_status_and_the_finish_reason(
    status_code: str | None, finish_reason: str | None, expected: CallStatus
) -> None:
    span = llm_span(1, status_code=status_code or "", finish_reason=finish_reason)
    if status_code is None:
        del span["status_code"]

    call = spans.parse_call(span)

    assert call is not None
    assert call.status == expected


def test_alternative_attribute_names_are_read_when_the_first_choice_is_missing() -> None:
    span = llm_span(2, finish_reason=None)
    for key in (
        "gen_ai.request.model",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "gen_ai.usage.total_tokens",
    ):
        del span["attributes"][key]
    span["attributes"] |= {
        "llm.model_name": "fallback-model",
        "llm.token_count.prompt": 11,
        "llm.token_count.completion": 4,
        "llm.token_count.total": 15,
        "gen_ai.response.finish_reasons": ["length"],
    }

    call = spans.parse_call(span)

    assert call is not None
    assert call.model == "fallback-model"
    assert (call.prompt_tokens, call.completion_tokens, call.total_tokens) == (11, 4, 15)
    assert call.finish_reason == "length"


def test_the_model_falls_back_to_the_span_name() -> None:
    span = llm_span(3)
    del span["attributes"]["gen_ai.request.model"]

    call = spans.parse_call(span)

    assert call is not None
    assert call.model == "orchestrator"  # from "chat orchestrator"


def test_a_span_without_attributes_is_a_bare_call() -> None:
    span = llm_span(4)
    del span["attributes"]
    del span["end_time"]

    call = spans.parse_call(span)

    assert call is not None
    assert call.duration_ms is None
    assert call.model == "orchestrator"
    assert call.prompt_tokens is None
    assert call.status == "unknown"
    assert call.content_captured is False


@pytest.mark.parametrize(
    "value",
    [True, -1, "12", None, [1], 1.5, {"n": 1}],
    ids=["bool", "negative", "string", "none", "list", "fraction", "dict"],
)
def test_a_token_count_that_is_not_a_whole_number_is_absent(value: Any) -> None:
    span = llm_span(5)
    span["attributes"]["gen_ai.usage.input_tokens"] = value

    call = spans.parse_call(span)

    assert call is not None
    assert call.prompt_tokens is None


def _broken(**changes: Any) -> Any:
    span = llm_span(6)
    span.update(changes)
    return span


@pytest.mark.parametrize(
    "span",
    [
        pytest.param("a string", id="not-an-object"),
        pytest.param(None, id="null"),
        pytest.param(_broken(context=None), id="no-context"),
        pytest.param(_broken(context={"span_id": "abc", "trace_id": trace_id(6)}), id="short-id"),
        pytest.param(
            _broken(context={"span_id": "ABCDEF0123456789", "trace_id": trace_id(6)}),
            id="upper-case-id",
        ),
        pytest.param(
            _broken(context={"span_id": span_id(6), "trace_id": "../x"}), id="bad-trace-id"
        ),
        pytest.param(_broken(start_time=None), id="no-start"),
        pytest.param(_broken(start_time="yesterday"), id="unreadable-start"),
        pytest.param(_broken(start_time=1700000000), id="numeric-start"),
    ],
)
def test_a_span_that_cannot_be_read_is_skipped(span: Any) -> None:
    assert spans.parse_call(span) is None
    assert spans.parse_detail(span) is None


def test_a_start_time_without_an_offset_is_utc() -> None:
    call = spans.parse_call(llm_span(8, start_time="2026-01-01T10:00:00"))

    assert call is not None
    assert call.started_at.utcoffset() is not None
    assert call.started_at.utcoffset().total_seconds() == 0  # type: ignore[union-attr]


def test_an_end_before_the_start_has_no_duration() -> None:
    span = llm_span(9)
    span["end_time"] = "2025-01-01T00:00:00+00:00"

    call = spans.parse_call(span)

    assert call is not None
    assert call.duration_ms is None


def test_long_fields_are_clipped() -> None:
    span = llm_span(10, extra={"litellm.request.route": "/" + "r" * 5_000})

    call = spans.parse_call(span)

    assert call is not None
    assert call.route is not None
    assert len(call.route) == spans.MAX_FIELD_CHARS


# --- messages ---------------------------------------------------------------------


def test_messages_come_from_the_indexed_attributes_in_order() -> None:
    span = llm_span(11, content=False)
    span["attributes"] |= {
        "llm.input_messages.1.message.role": "user",
        "llm.input_messages.1.message.content": "second",
        "llm.input_messages.0.message.role": "system",
        "llm.input_messages.0.message.content": "first",
        "llm.output_messages.0.message.role": "assistant",
        "llm.output_messages.0.message.content": "answer",
    }

    detail = spans.parse_detail(span)

    assert detail is not None
    assert [(m.role, m.text) for m in detail.input] == [("system", "first"), ("user", "second")]
    assert [(m.role, m.text) for m in detail.output] == [("assistant", "answer")]
    assert detail.call.content_captured is True


def test_tool_calls_read_as_name_and_arguments_lines() -> None:
    span = llm_span(12, content=False)
    span["attributes"] |= {
        "llm.output_messages.0.message.role": "assistant",
        "llm.output_messages.0.message.tool_calls.0.tool_call.function.name": "list_sessions",
        "llm.output_messages.0.message.tool_calls.0.tool_call.function.arguments": '{"limit": 3}',
        "llm.output_messages.0.message.tool_calls.1.tool_call.function.name": "get_time",
        "llm.output_messages.0.message.tool_calls.1.tool_call.function.arguments": "{}",
    }

    detail = spans.parse_detail(span)

    assert detail is not None
    assert [m.text for m in detail.output] == ['list_sessions({"limit": 3})\nget_time({})']


def test_json_messages_are_read_when_there_are_no_indexed_ones() -> None:
    span = llm_span(13, content=False)
    span["attributes"] |= {
        "gen_ai.input.messages": json.dumps(
            [
                {
                    "role": "user",
                    "content": [{"type": "text", "text": "look"}, {"type": "image_url"}],
                },
                {"role": "tool", "content": None},
            ]
        ),
        "gen_ai.output.messages": json.dumps(
            [
                {
                    "role": "assistant",
                    "content": "calling",
                    "tool_calls": [{"function": {"name": "search", "arguments": {"q": "x"}}}],
                },
                {"role": "assistant", "content": "plain", "tool_calls": None},
            ]
        ),
    }

    detail = spans.parse_detail(span)

    assert detail is not None
    assert detail.call.content_captured is True
    assert [(m.role, m.text) for m in detail.input] == [("user", "look\n[image_url]"), ("tool", "")]
    assert [m.text for m in detail.output] == ['calling\nsearch({"q":"x"})', "plain"]


@pytest.mark.parametrize(
    "value",
    ["{not json", "42", '"text"', '{"role": "user"}', '[1, null, "x"]', 7, None],
    ids=["broken", "number", "string", "object", "non-objects", "int", "none"],
)
def test_json_messages_that_are_not_a_list_of_objects_give_nothing(value: Any) -> None:
    span = llm_span(14, content=False)
    span["attributes"]["gen_ai.input.messages"] = value

    detail = spans.parse_detail(span)

    assert detail is not None
    assert detail.input == []


@pytest.mark.parametrize(
    ("length", "truncated"),
    [(MAX_MESSAGE_CHARS - 1, False), (MAX_MESSAGE_CHARS, False), (MAX_MESSAGE_CHARS + 1, True)],
    ids=["below", "exactly", "above"],
)
def test_a_message_is_clipped_at_the_limit(length: int, truncated: bool) -> None:
    span = llm_span(15, content=False)
    span["attributes"] |= {
        "llm.input_messages.0.message.role": "user",
        "llm.input_messages.0.message.content": "x" * length,
    }

    detail = spans.parse_detail(span)

    assert detail is not None
    assert len(detail.input[0].text) == min(length, MAX_MESSAGE_CHARS)
    assert detail.input[0].truncated is truncated


def test_a_span_with_no_recorded_content_has_no_messages() -> None:
    detail = spans.parse_detail(llm_span(16, content=False))

    assert detail is not None
    assert detail.call.content_captured is False
    assert detail.input == []
    assert detail.output == []
