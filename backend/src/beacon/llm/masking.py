"""Secrets in the text of a traced call, replaced before it reaches the panel.

Phoenix stores prompts, answers and tool arguments exactly as the model proxy
exported them, so a pasted key or a ``password=...`` in a prompt is in there.
The panel shows that text to whoever is logged in, so every free-text value of
a call goes through the scanner that hook events already use
(``beacon.ingest.redaction.redact_text``): the same rules, the same marker, the
same treatment of a text that was cut. Phoenix itself keeps the original.

Tool-call arguments need no case of their own: the parser has already rendered
them into the message text (``name(arguments)``), JSON or not, and the rules
read a JSON-escaped quote (``\\"password\\": \\"...\\"``) like a plain one.

**Bounded cost.** The scanner is linear, but a call may hold thousands of
messages (the client caps only the size of the whole answer). Each side of a
call is scanned up to ``MASK_BUDGET_CHARS`` characters, counting what every
scan costs beyond its length; the messages past that are not shown at all
(never shown unscanned), and one placeholder says so in their place.
"""

from dataclasses import replace

from beacon.ingest.redaction import CUT_MARKER, redact_text, scan_cost
from beacon.llm.spans import MAX_FIELD_CHARS, MAX_MESSAGE_CHARS, Call, CallDetail, Message

# About a quarter of a second of scanning per side.
MASK_BUDGET_CHARS = 300_000
# The fixed price of one scan (every rule is started), in characters of plain
# scanning (measured). With it and ``scan_cost`` (a text that ends in the cut
# marker is also searched for a secret the cut interrupted, which can cost a
# hundred times its length), a call of thousands of tiny messages, or of
# messages that end in a long word and "…", stays within the budget too.
SCAN_COST_CHARS = 50
OMITTED = "[not shown: this call has more text than Beacon masks; Phoenix has it]"


def mask_call(call: Call) -> Call:
    """``call`` with its text fields (a few hundred characters at most) masked."""
    return replace(
        call,
        model=_field(call.model),
        upstream_model=_field(call.upstream_model),
        finish_reason=_field(call.finish_reason),
        caller=_field(call.caller),
        route=_field(call.route),
    )


def mask_calls(calls: list[Call]) -> list[Call]:
    return [mask_call(call) for call in calls]


def mask_detail(detail: CallDetail) -> CallDetail:
    return CallDetail(mask_call(detail.call), _mask_side(detail.input), _mask_side(detail.output))


def _field(value: str | None) -> str | None:
    return None if value is None else redact_text(_field_source(value), MAX_FIELD_CHARS)


def _field_source(value: str) -> str:
    # The parser clips a field at MAX_FIELD_CHARS without a marker, so a field
    # that long may have been cut: with the marker, the scanner also withholds
    # a secret the clip interrupted (as for a message, below).
    return value + CUT_MARKER if len(value) >= MAX_FIELD_CHARS else value


def _message_source(message: Message) -> str:
    # The parser clips a long text without a marker; the scanner reads a marker
    # as "cut here" and so also withholds a secret that the clip interrupted.
    return message.text + CUT_MARKER if message.truncated else message.text


def _scan_cost(source: str) -> int:
    return scan_cost(source) + SCAN_COST_CHARS


def _mask_side(messages: list[Message]) -> list[Message]:
    budget = MASK_BUDGET_CHARS
    masked = []
    for message in messages:
        text, role = _message_source(message), _field_source(message.role)
        budget -= _scan_cost(text) + _scan_cost(role)
        if budget < 0:
            # Nothing from here on is scanned, so nothing of it is shown, not
            # even a role: one placeholder stands for all of it.
            masked.append(Message(role="unknown", text=OMITTED, truncated=False))
            break
        masked.append(_mask_message(message, text, role))
    return masked


def _mask_message(message: Message, text: str, role: str) -> Message:
    """``message`` masked; ``text`` and ``role`` are its sources (see above)."""
    clean = redact_text(text, MAX_MESSAGE_CHARS)
    # A secret becomes a longer marker, so the text may have outgrown the limit
    # and been cut again.
    cut_again = clean.endswith(CUT_MARKER) and not text.endswith(CUT_MARKER)
    return Message(
        role=redact_text(role, MAX_FIELD_CHARS) or "unknown",
        text=clean,
        truncated=message.truncated or cut_again,
    )
