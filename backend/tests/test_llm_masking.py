"""Masking the text of a traced call: the bounds the API tests do not cover."""

from typing import Any

import pytest

from beacon.llm import masking
from beacon.llm.masking import MASK_BUDGET_CHARS, OMITTED, mask_detail
from beacon.llm.spans import MAX_MESSAGE_CHARS, CallDetail, parse_detail
from beacon.secret_scan import WITHHELD
from tests.fakes.fake_phoenix import llm_span

API_KEY = "sk-" + "x" * 30


def _detail(**extra: Any) -> CallDetail:
    detail = parse_detail(llm_span(1, content=False, extra=extra))
    assert detail is not None
    return detail


def _messages(side: str, texts: list[str]) -> dict[str, str]:
    attributes = {}
    for index, text in enumerate(texts):
        prefix = f"llm.{side}_messages.{index}.message."
        attributes |= {prefix + "role": "user", prefix + "content": text}
    return attributes


def test_a_message_that_fits_the_budget_is_masked_and_the_rest_is_not_shown_at_all() -> None:
    full = "word " * (MAX_MESSAGE_CHARS // 5)
    fits = MASK_BUDGET_CHARS // len(full)
    texts = [full] * (fits + 1) + [f"after the budget {API_KEY}", "another"]

    masked = mask_detail(_detail(**_messages("input", texts))).input

    assert len(masked) == len(texts)
    assert masked[fits - 1].text == full
    # Past the budget nothing is shown, so nothing unscanned can reach the panel.
    assert [m.text for m in masked[fits:]] == [OMITTED] * 3
    assert {m.role for m in masked[fits:]} == {"user"}


def test_each_side_has_its_own_budget() -> None:
    big = "word " * (MAX_MESSAGE_CHARS // 5)
    attributes = _messages("input", [big] * (MASK_BUDGET_CHARS // MAX_MESSAGE_CHARS + 5))
    attributes |= _messages("output", [f"the answer {API_KEY}"])

    detail = mask_detail(_detail(**attributes))

    assert detail.input[-1].text == OMITTED
    assert detail.output[0].text == f"the answer {WITHHELD}"


def test_a_secret_is_masked_even_in_the_last_message_that_fits() -> None:
    text = API_KEY + " " * (MAX_MESSAGE_CHARS - len(API_KEY))
    texts = [text] * (MASK_BUDGET_CHARS // MAX_MESSAGE_CHARS)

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
