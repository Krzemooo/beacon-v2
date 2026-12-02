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
call is scanned up to ``MASK_BUDGET_CHARS`` characters; a message past that is
not shown at all (never shown unscanned), and says so in its place.
"""

from dataclasses import replace

from beacon.ingest.redaction import CUT_MARKER, redact_text
from beacon.llm.spans import MAX_FIELD_CHARS, MAX_MESSAGE_CHARS, Call, CallDetail, Message

# About a quarter of a second of scanning per side.
MASK_BUDGET_CHARS = 300_000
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


def mask_detail(detail: CallDetail) -> CallDetail:
    return CallDetail(mask_call(detail.call), _mask_side(detail.input), _mask_side(detail.output))


def _field(value: str | None) -> str | None:
    return None if value is None else redact_text(value, MAX_FIELD_CHARS)


def _mask_side(messages: list[Message]) -> list[Message]:
    budget = MASK_BUDGET_CHARS
    masked = []
    for message in messages:
        budget -= len(message.text)
        if budget >= 0:
            masked.append(_mask_message(message))
        else:
            masked.append(
                Message(role=_field(message.role) or "unknown", text=OMITTED, truncated=False)
            )
    return masked


def _mask_message(message: Message) -> Message:
    # The parser clips a long text without a marker; the scanner reads a marker
    # as "cut here" and so also withholds a secret that the clip interrupted.
    source = message.text + CUT_MARKER if message.truncated else message.text
    clean = redact_text(source, MAX_MESSAGE_CHARS)
    # A secret becomes a longer marker, so the text may have outgrown the limit
    # and been cut again.
    cut_again = clean.endswith(CUT_MARKER) and not source.endswith(CUT_MARKER)
    return Message(
        role=_field(message.role) or "unknown",
        text=clean,
        truncated=message.truncated or cut_again,
    )
