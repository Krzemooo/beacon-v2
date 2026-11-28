"""One-line alert summaries from the ``fast`` model.

``one_line_summary(facts, last_event_id)`` asks the fast model why a session
needs (or does not need) the operator, and gets back a verdict from a fixed
list and one line of at most 160 characters. The notifier (PLAN-010) puts
that line in an alert.

The rule that shapes everything here: **an alert is never delayed or lost
because of AI.** No model configured, a model that is down, slow (over
4 s), or answers anything but the schema: the result is ``None`` and the
alert goes out without a line. Nothing raises.

The facts are the same whitelist type the chat's ``get_session`` returns,
fenced as untrusted. Even if session text talks the model into something,
the output can only be one of seven verdicts and one short line of plain
text.

Run it by hand against a real session (in the container)::

    python -m beacon.ai.alerts <session_id>
"""

import asyncio
import json
import sys
from collections import OrderedDict
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import desc, select

from beacon.ai import fence, prompts
from beacon.ai.client import AiClient, AiFailed, AiUnavailable
from beacon.ai.fence import SessionFacts
from beacon.ai.tools.read import ToolContext, session_with_events
from beacon.config import Settings
from beacon.db import create_engine, create_session_factory
from beacon.models import AgentSession, Event

TIMEOUT_SECONDS = 4.0
MAX_LINE = 160
CACHE_SIZE = 512

Verdict = Literal[
    "needs_permission", "needs_input", "failed", "finished", "stalled", "working", "unclear"
]


class AlertLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: Verdict
    line: str = Field(min_length=1, max_length=MAX_LINE)


# What the model must answer: the same model as a JSON schema, so the
# server's constrained decoding and our validation agree.
SCHEMA = AlertLine.model_json_schema()
SCHEMA.pop("title", None)

# Answers already given, keyed by (session_id, last event_id): a session that
# has not moved since is not asked about twice. An OrderedDict used as a
# small LRU: move_to_end on a hit, popitem(last=False) drops the oldest.
#
# Why not functools.lru_cache? On an ``async def`` it would cache the
# *coroutine object*, which can be awaited only once; the second caller
# would get "cannot reuse already awaited coroutine". And it would also
# cache failures, which must be retried next time.
_cache: OrderedDict[tuple[str, str], AlertLine] = OrderedDict()


def _remember(key: tuple[str, str], value: AlertLine) -> None:
    _cache[key] = value
    _cache.move_to_end(key)
    while len(_cache) > CACHE_SIZE:
        _cache.popitem(last=False)


def _clean(line: str) -> str:
    # One line: whatever the model put in, newlines and runs of spaces
    # become single spaces.
    return " ".join(line.split())


async def one_line_summary(
    ai: AiClient, facts: SessionFacts, last_event_id: str | None
) -> AlertLine | None:
    """The verdict and line for this session, or None (never raises)."""
    model = ai.settings.ai_fast
    if not ai.settings.ai_enabled or model is None:
        return None
    key = (facts.session_id, last_event_id or "")
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    messages = [
        {"role": "system", "content": prompts.ALERT},
        {"role": "user", "content": "DATA:\n" + fence.fence(facts.as_dict(), "session-data")},
    ]
    try:
        # Two clocks: the SDK's own request timeout, and asyncio's around the
        # whole call in case the server trickles bytes slowly.
        text = await asyncio.wait_for(
            ai.complete_json(
                model=model,
                messages=messages,
                schema=SCHEMA,
                timeout_seconds=TIMEOUT_SECONDS,
                max_tokens=200,
            ),
            timeout=TIMEOUT_SECONDS + 0.5,
        )
        answer = AlertLine.model_validate(json.loads(text))
    except (AiFailed, AiUnavailable, TimeoutError, ValueError, ValidationError):
        # ValueError covers broken JSON (json.JSONDecodeError is one).
        return None
    answer = AlertLine(verdict=answer.verdict, line=_clean(answer.line))
    _remember(key, answer)
    return answer


async def summary_for(settings: Settings, session_id: str, ai: AiClient) -> AlertLine | None:
    """Load a session's facts and summarise it (the CLI, and PLAN-010)."""
    engine = create_engine(settings.database_url)
    try:
        async with create_session_factory(engine)() as db:
            row = await db.get(AgentSession, session_id)
            if row is None:
                return None
            facts = await session_with_events(ToolContext(db=db, settings=settings), row)
            last = await db.scalar(
                select(Event.event_id)
                .where(Event.session_id == session_id)
                .order_by(desc(Event.received_at))
                .limit(1)
            )
    finally:
        await engine.dispose()
    return await one_line_summary(ai, facts, last)


async def _main(session_id: str) -> int:
    settings = Settings()
    if not settings.ai_enabled:
        print("AI is not configured (BEACON_AI_BASE_URL is unset)", file=sys.stderr)
        return 2
    ai = AiClient(settings)
    try:
        answer = await summary_for(settings, session_id, ai)
    finally:
        await ai.close()
    if answer is None:
        print("no summary (unknown session, or the fast model failed or timed out)")
        return 1
    print(f"{answer.verdict}: {answer.line}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: python -m beacon.ai.alerts <session_id>", file=sys.stderr)
        sys.exit(2)
    sys.exit(asyncio.run(_main(sys.argv[1])))
