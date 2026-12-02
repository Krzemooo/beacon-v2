"""Masking the text of a traced call: the bounds the API tests do not cover."""

from typing import Any

import pytest

from beacon.ingest import redaction
from beacon.llm import masking
from beacon.llm.masking import MASK_BUDGET_CHARS, OMITTED, SCAN_COST_CHARS, mask_detail
from beacon.llm.spans import MAX_FIELD_CHARS, MAX_MESSAGE_CHARS, CallDetail, Message, parse_detail
from beacon.secret_scan import WITHHELD
from tests.fakes.fake_phoenix import llm_span

API_KEY = "sk-" + "x" * 30
# The one message that stands for everything past the budget.
PLACEHOLDER = Message(role="unknown", text=OMITTED, truncated=False)


def _detail(**extra: Any) -> CallDetail:
    detail = parse_detail(llm_span(1, content=False, extra=extra))
    assert detail is not None
    return detail


def _messages(side: str, texts: list[str], role: str = "user") -> dict[str, str]:
    attributes = {}
    for index, text in enumerate(texts):
        prefix = f"llm.{side}_messages.{index}.message."
        attributes |= {prefix + "role": role, prefix + "content": text}
    return attributes


def test_a_message_that_fits_the_budget_is_masked_and_the_rest_is_not_shown_at_all() -> None:
    full = "word " * (MAX_MESSAGE_CHARS // 5)
    fits = MASK_BUDGET_CHARS // (len(full) + len("user") + 2 * SCAN_COST_CHARS)
    texts = [full] * (fits + 1) + [f"after the budget {API_KEY}", "another"]

    masked = mask_detail(_detail(**_messages("input", texts))).input

    assert masked[fits - 1].text == full
    # Past the budget nothing is shown, not even a role: one placeholder stands
    # for the rest, so nothing unscanned can reach the panel.
    assert masked[fits:] == [PLACEHOLDER]


def test_each_side_has_its_own_budget() -> None:
    big = "word " * (MAX_MESSAGE_CHARS // 5)
    attributes = _messages("input", [big] * (MASK_BUDGET_CHARS // MAX_MESSAGE_CHARS + 5))
    attributes |= _messages("output", [f"the answer {API_KEY}"])

    detail = mask_detail(_detail(**attributes))

    assert detail.input[-1].text == OMITTED
    assert detail.output[0].text == f"the answer {WITHHELD}"


def test_a_secret_is_masked_even_in_the_last_message_that_fits() -> None:
    text = API_KEY + " " * (MAX_MESSAGE_CHARS - len(API_KEY))
    texts = [text] * (MASK_BUDGET_CHARS // (len(text) + len("user") + 2 * SCAN_COST_CHARS))

    masked = mask_detail(_detail(**_messages("input", texts))).input

    assert all(m.text.startswith(WITHHELD) for m in masked)


def test_the_scanner_runs_once_per_message_never_on_the_whole_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[int] = []
    real = masking.redact_text

    def spy(text: str, limit: int) -> str:
        seen.append(len(text))
        return real(text, limit)

    monkeypatch.setattr(masking, "redact_text", spy)

    mask_detail(_detail(**_messages("input", ["x" * 100_000, "short"])))

    # The parser clips a message at 8,000 characters (plus the cut marker) before
    # anything is scanned; the 100,000 characters never reach the scanner.
    assert max(seen) <= MAX_MESSAGE_CHARS + 1


@pytest.mark.parametrize("text", ["a…", "a" * 1_000 + "…"], ids=["tiny", "long-word"])
def test_texts_that_end_in_the_cut_marker_pay_for_their_tail_scans(
    monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    # A text or role that ends in "…" is also searched for a secret the cut
    # interrupted: every filler is tried after its last words, which costs far
    # more than its length. The work the rules do there stays within the budget.
    tails: list[int] = []
    real = redaction._tail_secret_start

    def spy(tail: str) -> int | None:
        tails.append(len(tail))
        return real(tail)

    monkeypatch.setattr(redaction, "_tail_secret_start", spy)
    texts = [text] * 1_000

    masked = mask_detail(_detail(**_messages("input", texts, role="r…"))).input

    fillers = 2 * (redaction.TAIL_FILL + 1)
    work = sum(fillers * (length + redaction.TAIL_FILL) for length in tails)
    assert 0 < work <= MASK_BUDGET_CHARS
    assert masked[-1] == PLACEHOLDER


def test_a_secret_cut_by_the_clip_of_a_short_field_is_withheld() -> None:
    # The parser clips a field without a marker; what is left of the token
    # after the clip is too short for any rule.
    model = "m" * (MAX_FIELD_CHARS - 20) + " ghp_" + "a1" * 20
    detail = _detail(**{"gen_ai.request.model": model})
    assert detail.call.model is not None
    assert "ghp_" in detail.call.model

    masked = mask_detail(detail).call.model

    assert masked is not None
    assert masked.startswith("m" * (MAX_FIELD_CHARS - 20) + " ")
    assert "ghp_" not in masked
    assert len(masked) <= MAX_FIELD_CHARS
