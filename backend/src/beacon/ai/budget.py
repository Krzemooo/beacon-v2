"""How much history fits in the model's context.

Tokens are estimated from characters (``chars / 3``): crude, but
conservative for Polish, which tokenises worse than English, and it needs no
tokenizer for a model Beacon does not know. Each model's real count comes
back as ``usage.prompt_tokens``; ``calibrate`` keeps the ratio between the
two, so the estimate corrects itself after the first answer.
"""

import json
from typing import Any

CHARS_PER_TOKEN = 3
# Left free for the model's answer.
RESERVE_TOKENS = 2048

# model -> (real tokens / estimated tokens), from the last answer.
_ratio: dict[str, float] = {}


def estimate(text: str, model: str | None = None) -> int:
    raw = len(text) // CHARS_PER_TOKEN + 1
    return int(raw * _ratio.get(model or "", 1.0)) + 1


def message_tokens(message: dict[str, Any], model: str | None = None) -> int:
    # The JSON form counts the role, tool calls and ids as well.
    return estimate(json.dumps(message, ensure_ascii=False), model) + 4


def calibrate(model: str, estimated: int, actual: int | None) -> None:
    """Remember how far off the estimate was, within sane bounds (one odd
    answer must not make the budget useless)."""
    if not actual or estimated <= 0:
        return
    raw_estimate = estimated / _ratio.get(model, 1.0)
    _ratio[model] = min(max(actual / raw_estimate, 0.5), 3.0)


class OverBudget(Exception):
    """Even the newest message alone does not fit."""


def fit(
    messages: list[dict[str, Any]], available: int, model: str | None = None
) -> tuple[list[dict[str, Any]], int]:
    """The newest messages that fit in ``available`` tokens, and how many
    older ones were left out.

    The kept part always starts at a ``user`` message: cutting between an
    assistant's tool calls and their results would leave the API a tool
    result with no call, which it rejects.
    """
    kept: list[dict[str, Any]] = []
    used = 0
    for message in reversed(messages):
        cost = message_tokens(message, model)
        if used + cost > available:
            break
        kept.append(message)
        used += cost
    kept.reverse()
    while kept and kept[0].get("role") != "user":
        kept.pop(0)
    if not kept and messages:
        raise OverBudget("the latest message alone is larger than the model's context")
    return kept, len(messages) - len(kept)
