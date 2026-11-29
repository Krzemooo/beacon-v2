"""The chat summariser holds no lock while the model works (audit LOG-5).

The summary is written from a snapshot read before the model call. While
the model thinks (up to two minutes) the chat must still be able to answer
(the advisory lock is free), an Approve click must be able to append a
message (the conversation row is not locked), and a conversation that
changed meanwhile must not get a stale summary.
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.ai import store, summaries
from beacon.ai.client import AiClient
from beacon.ai.runner import LOCK_CLASS
from beacon.config import Settings
from beacon.db import create_engine, create_session_factory
from tests.ai_helpers import new_conversation
from tests.board_helpers import fetch, run_db
from tests.fakes.openai_server import FakeOpenAI

SUMMARY = "They asked fifteen questions; all answered."
# 30 messages, the last 12 kept: seq 19 (a user message) is the first one kept.
FOLDED_UPTO = 18


class BusyModel(AiClient):
    """A model that, while "thinking", lets the test act as the rest of the
    app does (``during``) and then answers with ``SUMMARY``."""

    def __init__(self, settings: Settings, during: Callable[[], Awaitable[None]]) -> None:
        super().__init__(settings)
        self.during = during
        self.calls = 0

    async def complete_text(
        self, *, model: str, messages: list[dict[str, Any]], max_tokens: int = 800
    ) -> str:
        self.calls += 1
        await self.during()
        return SUMMARY


def chat(settings: Settings, pairs: int = 15) -> str:
    cid = new_conversation(settings)

    async def go(db: AsyncSession) -> None:
        for i in range(pairs):
            await store.append_message(db, cid, "user", f"question {i}")
            await store.append_message(db, cid, "assistant", f"answer {i}", state="complete")

    run_db(settings, go)
    return cid


def summarize_while(
    settings: Settings, cid: str, during: Callable[[AsyncSession], Awaitable[None]]
) -> tuple[bool, BusyModel]:
    """Run the summariser; ``during`` runs in a second session while the
    model call is in flight. Returns the summariser's result and the model."""

    async def go() -> tuple[bool, BusyModel]:
        engine = create_engine(settings.database_url)
        sessions = create_session_factory(engine)

        async def probe() -> None:
            async with sessions() as other:
                # A held lock must fail fast, not make the test wait for it.
                await other.execute(text("SET LOCAL lock_timeout = '500ms'"))
                await during(other)
                await other.commit()

        model = BusyModel(settings, probe)
        try:
            async with sessions() as db:
                done = await summaries.summarize(db, model, settings, cid)
                await db.commit()
            return done, model
        finally:
            await model.close()
            await engine.dispose()

    return asyncio.run(go())


def test_the_chat_can_answer_while_the_model_summarises(
    ai_settings: Settings, fake_ai: FakeOpenAI
) -> None:
    cid = chat(ai_settings)
    seen: list[bool] = []

    async def during(other: AsyncSession) -> None:
        got = await other.scalar(
            text("SELECT pg_try_advisory_lock(:cls, hashtext(:cid))"),
            {"cls": LOCK_CLASS, "cid": cid},
        )
        seen.append(bool(got))
        if got:  # the chat runner's session lock, released at once
            await other.execute(
                text("SELECT pg_advisory_unlock(:cls, hashtext(:cid))"),
                {"cls": LOCK_CLASS, "cid": cid},
            )

    done, _ = summarize_while(ai_settings, cid, during)

    assert seen == [True]
    assert done is True


def test_a_message_can_be_appended_while_the_model_summarises(
    ai_settings: Settings, fake_ai: FakeOpenAI
) -> None:
    cid = chat(ai_settings)

    async def during(other: AsyncSession) -> None:
        # What an Approve click does: lock the conversation row, add a message.
        await store.append_message(other, cid, "user", "a late question")

    done, _ = summarize_while(ai_settings, cid, during)

    assert done is True
    [row] = fetch(ai_settings, "SELECT summary, summary_upto_seq FROM conversations")
    assert row.summary == SUMMARY
    # The late message is after the folded range: kept word for word.
    assert row.summary_upto_seq == FOLDED_UPTO
    [count] = fetch(ai_settings, "SELECT count(*) AS n FROM messages")
    assert count.n == 31


def test_a_conversation_summarised_meanwhile_is_not_overwritten(
    ai_settings: Settings, fake_ai: FakeOpenAI
) -> None:
    cid = chat(ai_settings)

    async def during(other: AsyncSession) -> None:
        # Another summariser got there first, further along.
        await other.execute(
            text("UPDATE conversations SET summary = 'newer', summary_upto_seq = 24")
        )

    done, _ = summarize_while(ai_settings, cid, during)

    assert done is False
    [row] = fetch(ai_settings, "SELECT summary, summary_upto_seq FROM conversations")
    assert (row.summary, row.summary_upto_seq) == ("newer", 24)
    assert fetch(ai_settings, "SELECT 1 FROM embeddings WHERE source_kind = 'chat_summary'") == []


def test_a_conversation_deleted_meanwhile_is_skipped(
    ai_settings: Settings, fake_ai: FakeOpenAI
) -> None:
    cid = chat(ai_settings)

    async def during(other: AsyncSession) -> None:
        await other.execute(text("DELETE FROM conversations"))

    done, _ = summarize_while(ai_settings, cid, during)

    assert done is False


def test_a_turn_that_started_meanwhile_defers_the_write(
    ai_settings: Settings, fake_ai: FakeOpenAI
) -> None:
    cid = chat(ai_settings)

    async def go() -> bool:
        engine = create_engine(ai_settings.database_url)
        holder = await engine.connect()  # the chat runner's long-lived connection

        async def turn_starts() -> None:
            got = await holder.scalar(
                text("SELECT pg_try_advisory_lock(:cls, hashtext(:cid))"),
                {"cls": LOCK_CLASS, "cid": cid},
            )
            assert got, "the chat must be able to start a turn while the model works"

        model = BusyModel(ai_settings, turn_starts)
        try:
            async with create_session_factory(engine)() as db:
                done = await summaries.summarize(db, model, ai_settings, cid)
                await db.commit()
                return done
        finally:
            await holder.close()
            await model.close()
            await engine.dispose()

    assert asyncio.run(go()) is False
    [row] = fetch(ai_settings, "SELECT summary, summary_upto_seq FROM conversations")
    assert row.summary is None and row.summary_upto_seq is None


def test_a_short_conversation_never_calls_the_model(
    ai_settings: Settings, fake_ai: FakeOpenAI
) -> None:
    cid = chat(ai_settings, 3)

    async def during(other: AsyncSession) -> None:
        raise AssertionError("the model must not be called")

    done, model = summarize_while(ai_settings, cid, during)

    assert done is False
    assert model.calls == 0


class FailingModel(AiClient):
    """A model whose call fails; counts the calls."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.calls = 0

    async def complete_text(
        self, *, model: str, messages: list[dict[str, Any]], max_tokens: int = 800
    ) -> str:
        self.calls += 1
        raise RuntimeError("the model is down")


class ScriptedModel(AiClient):
    """Answers ``SUMMARY``, except for the call number in ``fail_on`` (1-based)."""

    def __init__(self, settings: Settings, fail_on: int | None = None) -> None:
        super().__init__(settings)
        self.fail_on = fail_on
        self.calls = 0

    async def complete_text(
        self, *, model: str, messages: list[dict[str, Any]], max_tokens: int = 800
    ) -> str:
        self.calls += 1
        if self.calls == self.fail_on:
            raise RuntimeError("the model is down")
        return SUMMARY


def test_a_failing_model_leaves_no_transaction_or_lock_and_writes_nothing(
    ai_settings: Settings, fake_ai: FakeOpenAI
) -> None:
    cid = chat(ai_settings)

    async def go() -> tuple[bool | None, bool]:
        engine = create_engine(ai_settings.database_url)
        sessions = create_session_factory(engine)
        model = FailingModel(ai_settings)
        try:
            async with sessions() as db:
                with pytest.raises(RuntimeError, match="the model is down"):
                    await summaries.summarize(db, model, ai_settings, cid)
                assert not db.in_transaction()
            async with sessions() as other:
                # Fail fast rather than wait if the row were still locked.
                await other.execute(text("SET LOCAL lock_timeout = '500ms'"))
                got = await other.scalar(
                    text("SELECT pg_try_advisory_lock(:cls, hashtext(:cid))"),
                    {"cls": LOCK_CLASS, "cid": cid},
                )
                await other.execute(
                    text("SELECT 1 FROM conversations WHERE conversation_id = :cid FOR UPDATE"),
                    {"cid": cid},
                )
                await other.execute(
                    text("SELECT pg_advisory_unlock(:cls, hashtext(:cid))"),
                    {"cls": LOCK_CLASS, "cid": cid},
                )
                await other.commit()
            return got, model.calls == 1
        finally:
            await model.close()
            await engine.dispose()

    got, called = asyncio.run(go())

    assert got is True
    assert called is True
    [row] = fetch(ai_settings, "SELECT summary, summary_upto_seq FROM conversations")
    assert row.summary is None and row.summary_upto_seq is None
    assert fetch(ai_settings, "SELECT 1 FROM embeddings WHERE source_kind = 'chat_summary'") == []


def test_a_conversation_with_a_running_turn_never_calls_the_model(
    ai_settings: Settings, fake_ai: FakeOpenAI
) -> None:
    cid = chat(ai_settings)

    async def go() -> tuple[bool, int]:
        engine = create_engine(ai_settings.database_url)
        holder = await engine.connect()  # a turn's long-lived connection
        model = ScriptedModel(ai_settings)
        try:
            got = await holder.scalar(
                text("SELECT pg_try_advisory_lock(:cls, hashtext(:cid))"),
                {"cls": LOCK_CLASS, "cid": cid},
            )
            assert got
            async with create_session_factory(engine)() as db:
                done = await summaries.summarize(db, model, ai_settings, cid)
                await db.commit()
            return done, model.calls
        finally:
            await holder.close()
            await model.close()
            await engine.dispose()

    done, calls = asyncio.run(go())

    assert done is False
    assert calls == 0
    [row] = fetch(ai_settings, "SELECT summary, summary_upto_seq FROM conversations")
    assert row.summary is None and row.summary_upto_seq is None


def test_the_idle_summariser_commits_each_conversation_separately(
    ai_settings: Settings, fake_ai: FakeOpenAI, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = chat(ai_settings)
    second = chat(ai_settings)
    model = ScriptedModel(ai_settings, fail_on=2)
    monkeypatch.setattr(summaries, "get_settings", lambda: ai_settings)
    monkeypatch.setattr(summaries.client, "shared", lambda settings: model)
    monkeypatch.setattr(summaries, "idle_candidates", lambda db, now: _candidates([first, second]))

    async def go(db: AsyncSession) -> None:
        with pytest.raises(RuntimeError, match="the model is down"):
            await summaries.chat_summarize(db, {})

    run_db(ai_settings, go)

    assert model.calls == 2
    rows = fetch(
        ai_settings,
        "SELECT conversation_id, summary, summary_upto_seq FROM conversations",
    )
    by_id = {r.conversation_id: (r.summary, r.summary_upto_seq) for r in rows}
    assert by_id == {first: (SUMMARY, FOLDED_UPTO), second: (None, None)}


async def _candidates(ids: list[str]) -> list[str]:
    return ids
