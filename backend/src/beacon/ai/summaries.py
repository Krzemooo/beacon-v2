"""Chat summaries: older messages folded into ``conversations.summary``.

A long conversation outgrows the model's context. When the loop has to
leave older messages out (or a conversation has been idle for 30 minutes)
the worker's ``chat_summarize`` job asks the ``fast`` model to summarise
everything but the last ``KEEP_VERBATIM`` messages. The loop then sends
the summary (fenced: it was written from messages that quote session data)
followed by the messages after ``summary_upto_seq``, word for word.

The model call runs with no lock and no open transaction. A short
transaction then takes the conversation's advisory lock (the same key the
chat runner holds during a turn) with ``pg_try_advisory_xact_lock`` and its
row lock, checks that nobody summarised it meanwhile and writes. A
conversation answering right now is skipped and summarised next time. Each
conversation is its own transaction; the lock is released by its end,
whatever happens.

The summary is queued for embedding at once, so ``search_history`` finds
earlier conversations too.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.ai import budget, client, fence, prompts, store
from beacon.ai.client import AiClient
from beacon.ai.runner import LOCK_CLASS
from beacon.config import Settings, get_settings
from beacon.errors import NotFound
from beacon.models import ChatMessage, Conversation
from beacon.retrieval import chunk, enqueue
from beacon.worker.registry import periodic

log = logging.getLogger(__name__)

KEEP_VERBATIM = 12
# Not worth a model call for fewer new messages than this.
MIN_TO_FOLD = 4
IDLE = timedelta(minutes=30)
MAX_SUMMARY = 4_000
MAX_MESSAGE = 600


def ai_on(settings: Settings) -> bool:
    return settings.ai_enabled


def _render(row: ChatMessage) -> str:
    who = row.role if row.role != "tool" else f"tool {row.tool_name}"
    return f"{who}: {fence.clip(row.content or '', MAX_MESSAGE)}"


def _fits(rows: list[ChatMessage], cut: int, settings: Settings) -> int:
    """How many of the first ``cut`` messages fit in one summariser call
    (the fast model's context, BEACON_AI_FAST_CONTEXT_TOKENS). A very long
    backlog is folded in several runs, oldest first."""
    room = settings.ai_fast_context_tokens - budget.RESERVE_TOKENS - MAX_SUMMARY // 3
    used = 0
    fit = 0
    for row in rows[:cut]:
        used += budget.estimate(_render(row), settings.ai_fast) + 4
        if used > room:
            break
        fit += 1
    # Stop before an operator message, as above, so the rest starts with one.
    while 0 < fit < cut and rows[fit].role != "user":
        fit -= 1
    return fit


@dataclass(frozen=True)
class FoldPlan:
    """What the summariser read before the model call: the prompt, and the
    state of the conversation it was read from (to notice a change)."""

    title: str
    previous_summary: str | None
    previous_upto: int
    # The last message folded in: the new ``summary_upto_seq``.
    folded_upto: int
    prompt: list[dict[str, Any]]


async def _try_lock(db: AsyncSession, conversation_id: str) -> bool:
    """Take the conversation's advisory lock if no chat turn holds it.

    False means a turn is running (nothing was taken). True means the lock is
    now held until the end of the current transaction (``pg_try_advisory_xact_lock``),
    so it can never leak.
    """
    locked = await db.scalar(
        text("SELECT pg_try_advisory_xact_lock(:cls, hashtext(:cid))"),
        {"cls": LOCK_CLASS, "cid": conversation_id},
    )
    return bool(locked)


async def _plan(db: AsyncSession, settings: Settings, conversation_id: str) -> FoldPlan | None:
    """Read what to fold, without locking anything. None: nothing to do, or
    a turn is running right now (checked early only to save a model call)."""
    if not await _try_lock(db, conversation_id):
        return None
    conversation = await store.get_conversation(db, conversation_id)
    upto = conversation.summary_upto_seq or 0
    rows = [r for r in await store.messages(db, conversation_id) if r.seq > upto]
    cut = len(rows) - KEEP_VERBATIM
    # The kept part must start at an operator message, so a tool call is
    # never separated from its result (as in budget.fit).
    while 0 < cut < len(rows) and rows[cut].role != "user":
        cut += 1
    if cut < MIN_TO_FOLD or cut >= len(rows):
        return None
    cut = _fits(rows, cut, settings)
    if cut < MIN_TO_FOLD:
        return None
    old = rows[:cut]
    parts = []
    if conversation.summary:
        parts.append("Summary so far:\n" + fence.fence(conversation.summary, "summary"))
    parts.append(
        "Messages to fold in:\n" + fence.fence("\n".join(_render(r) for r in old), "conversation")
    )
    return FoldPlan(
        title=conversation.title,
        previous_summary=conversation.summary,
        previous_upto=upto,
        folded_upto=old[-1].seq,
        prompt=[
            {"role": "system", "content": prompts.SUMMARIZER},
            {"role": "user", "content": "\n\n".join(parts)},
        ],
    )


async def _store_summary(
    db: AsyncSession, settings: Settings, conversation_id: str, plan: FoldPlan, summary: str
) -> bool:
    """Write ``summary`` if the conversation is still as the plan found it.

    Messages appended during the model call do not matter: the summary
    covers ``plan.folded_upto`` and everything after it stays verbatim.
    Another summary, or a deleted conversation, does: False, and the next
    run starts again from what is there.
    """
    if not await _try_lock(db, conversation_id):
        return False
    try:
        conversation = await store.get_conversation(db, conversation_id, for_update=True)
    except NotFound:
        return False
    unchanged = (
        conversation.summary_upto_seq or 0
    ) == plan.previous_upto and conversation.summary == plan.previous_summary
    if not unchanged:
        return False
    conversation.summary = summary.strip()[:MAX_SUMMARY]
    conversation.summary_upto_seq = plan.folded_upto
    await db.flush()
    await store.announce(db, conversation_id)
    if enqueue.embed_on(settings):
        await enqueue.add(
            db,
            enqueue.Source(
                kind="chat_summary",
                source_id=conversation_id,
                chunks=chunk.summary_chunks(plan.title, conversation.summary),
                source_at=datetime.now(UTC),
                replace=True,
            ),
            datetime.now(UTC),
        )
    return True


async def summarize(
    db: AsyncSession, ai: AiClient, settings: Settings, conversation_id: str
) -> bool:
    """Fold the older messages of one conversation into its summary. False
    when there was nothing to do, it was busy, or it changed meanwhile.

    Unlike most services this one ends its transactions itself (a rollback
    after planning, a commit after writing), because it must not hold a
    transaction open across the model call (up to 120 s, during which the
    chat would answer "already answering" and an Approve click would wait on
    the row lock): a read-only transaction to plan, no transaction during
    the call, then a short one that locks, re-checks and writes.
    """
    plan = await _plan(db, settings, conversation_id)
    await db.rollback()  # end the read transaction: no snapshot or connection held
    if plan is None:
        return False
    model = settings.ai_fast
    assert model is not None  # ai_on: a base URL needs a model (config validation)
    summary = await ai.complete_text(model=model, messages=plan.prompt)
    stored = await _store_summary(db, settings, conversation_id, plan, summary)
    await db.commit()  # also releases the advisory lock
    return stored


async def idle_candidates(db: AsyncSession, now: datetime) -> list[str]:
    """Conversations idle for IDLE with enough unsummarised messages."""
    unsummarised = (
        select(ChatMessage.conversation_id)
        .join(Conversation, Conversation.conversation_id == ChatMessage.conversation_id)
        .where(
            Conversation.archived_at.is_(None),
            Conversation.updated_at < now - IDLE,
            ChatMessage.seq > func.coalesce(Conversation.summary_upto_seq, 0),
        )
        .group_by(ChatMessage.conversation_id)
        .having(func.count() > KEEP_VERBATIM + MIN_TO_FOLD)
        .limit(20)
    )
    return list((await db.scalars(unsummarised)).all())


@periodic("chat_summarize", every=600, timeout=180, when=ai_on)
async def chat_summarize(db: AsyncSession, payload: dict[str, Any]) -> None:
    """One conversation (``{"conversation_id": ...}``, queued by the loop
    when history no longer fits), or every idle one (the periodic run)."""
    settings = get_settings()
    if not settings.ai_enabled:
        return
    ai = client.shared(settings)
    if "conversation_id" in payload:
        await summarize(db, ai, settings, str(payload["conversation_id"]))
        return
    for conversation_id in await idle_candidates(db, datetime.now(UTC)):
        await summarize(db, ai, settings, conversation_id)
