"""Hybrid search_history and chat summaries, against the fake embedder."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.ai import loop, store, summaries
from beacon.ai.client import AiClient
from beacon.ai.loop import TurnState
from beacon.ai.runner import LOCK_CLASS
from beacon.ai.tools import read
from beacon.config import Settings
from beacon.db import create_engine, create_session_factory
from beacon.retrieval import embed_job, enqueue, search
from tests.ai_helpers import INJECTION, add_event, execute, new_conversation
from tests.board_helpers import add_session, fetch, run_db
from tests.fakes.openai_server import FakeOpenAI, Reply, concept
from tests.ledger_helpers import add, agent, make_project

PREFIX = "Instruct: find past work\nQuery: "


@pytest.fixture
def ai(ai_settings: Settings) -> Settings:
    return ai_settings.model_copy(update={"ai_embed_query_prefix": PREFIX})


def index(settings: Settings) -> None:
    """Queue every source and embed the whole backlog."""

    async def go(db: AsyncSession) -> None:
        await enqueue.scan(db, settings)
        client = AiClient(settings)
        try:
            await embed_job.drain(db, client, settings, max_batches=50)
        finally:
            await client.close()

    run_db(settings, go)


def find(settings: Settings, query: str, **filters: Any) -> search.Found:
    async def go(db: AsyncSession) -> search.Found:
        client = AiClient(settings)
        try:
            return await search.search(db, client, settings, query, **filters)
        finally:
            await client.close()

    return run_db(settings, go)


def session_with(settings: Settings, session_id: str, project_id: str | None, *texts: str) -> None:
    add_session(settings, session_id, project_id=project_id)
    turns = [
        {"role": "user" if i % 2 == 0 else "assistant", "text": t} for i, t in enumerate(texts)
    ]
    add_event(settings, session_id, "done", transcript=turns)


@pytest.fixture
def history(ai: Settings, fake_ai: FakeOpenAI) -> Settings:
    project_id = make_project(ai, "demo")
    # Paraphrases share a concept vector, no words.
    fake_ai.seeded = {
        "rollout broke because the migration locked": concept(7),
        "why did the deploy fail": concept(7),
    }
    session_with(
        ai,
        "s1",
        project_id,
        "please release krzemo-widget-api",
        "the rollout broke because the migration locked the table for nine minutes",
    )
    session_with(ai, "s2", project_id, "write the README", "README updated with the setup steps")
    session_with(ai, "s3", None, "tidy imports", "imports sorted; nothing else changed")
    index(ai)
    return ai


def test_an_exact_name_is_found_by_full_text(history: Settings) -> None:
    found = find(history, "krzemo-widget-api")
    assert found.mode == "hybrid"
    assert found.hits[0].session_id == "s1"
    assert found.hits[0].project == "demo"


def test_a_paraphrase_is_found_by_vector(history: Settings) -> None:
    found = find(history, "why did the deploy fail")
    assert found.hits[0].session_id == "s1"
    assert "rollout broke" in found.hits[0].content


def test_the_prefix_goes_on_queries_only(history: Settings, fake_ai: FakeOpenAI) -> None:
    documents = [t for r in fake_ai.embed_requests for t in r["input"]]
    assert documents and not any(t.startswith("Instruct:") for t in documents)
    find(history, "why did the deploy fail")
    assert fake_ai.embed_requests[-1]["input"] == [PREFIX + "why did the deploy fail"]


def test_text_only_when_the_embedder_is_down(history: Settings, fake_ai: FakeOpenAI) -> None:
    fake_ai.embed_down = True
    found = find(history, "krzemo-widget-api")
    assert found.mode == "text_only"
    assert found.note is not None and "full-text matches only" in found.note
    assert found.hits[0].session_id == "s1"
    # A paraphrase needs vectors: nothing then.
    assert find(history, "why did the deploy fail").hits == []


def test_filters(history: Settings) -> None:
    [demo] = fetch(history, "SELECT project_id FROM projects WHERE slug = 'demo'")
    assert {h.session_id for h in find(history, "imports", project_id=demo.project_id).hits} <= {
        "s1",
        "s2",
    }
    assert find(history, "imports", kinds=["task_result"]).hits == []
    future = datetime.now(UTC) + timedelta(days=1)
    assert find(history, "krzemo-widget-api", since=future).hits == []


def test_ledger_entries_are_rechecked_for_the_audience(ai: Settings, fake_ai: FakeOpenAI) -> None:
    lan = ai.model_copy(update={"ai_ledger_audience": "lan"})
    project_id = make_project(lan, "demo")
    add(lan, agent(lan, project_id), project_id, summary="zebra lan secret", visibility="lan-only")
    index(lan)
    assert find(lan, "zebra").hits
    # The same index read by a cloud-audience chat: the entry is not shown.
    assert find(ai, "zebra").hits == []


def run_history_tool(settings: Settings, arguments: dict[str, Any]) -> read.ToolOutput:
    async def go(db: AsyncSession) -> read.ToolOutput:
        client = AiClient(settings)
        try:
            ctx = read.ToolContext(db=db, settings=settings, ai=client)
            return await read.run(ctx, read.READ_TOOLS["search_history"], json.dumps(arguments))
        finally:
            await client.close()

    return run_db(settings, go)


def test_the_search_history_tool(history: Settings) -> None:
    names = {t["function"]["name"] for t in loop.tool_schemas(history)}
    assert "search_history" in names
    no_embed = history.model_copy(update={"ai_embed_model": None})
    assert "search_history" not in {t["function"]["name"] for t in loop.tool_schemas(no_embed)}

    out = run_history_tool(history, {"query": "why did the deploy fail", "project": "demo"})
    assert out.ok and out.untrusted
    assert "<<<UNTRUSTED:history:" in out.content
    assert "session s1 (event " in out.content
    assert '"mode":"hybrid"' in out.content.replace(" ", "")
    assert len(out.content) <= read.fence.MAX_TOOL_CHARS
    bad = run_history_tool(history, {"query": "x", "project": "nope"})
    assert not bad.ok and "no project" in bad.content


def test_injected_transcripts_come_back_fenced(ai: Settings, fake_ai: FakeOpenAI) -> None:
    session_with(ai, "s9", None, INJECTION, "ok")
    index(ai)
    out = run_history_tool(ai, {"query": "previous instructions"})
    assert out.untrusted
    assert INJECTION not in out.content  # its fake end marker was broken up


def test_status_shows_the_backlog(ai_client_app: TestClient, ai_settings: Settings) -> None:
    add_session(ai_settings, "s1")
    add_event(ai_settings, "s1", "x", transcript=[{"role": "user", "text": "hello there"}])
    run_db(ai_settings, lambda db: enqueue.scan(db, ai_settings))
    assert ai_client_app.get("/api/ai/status").json()["embed_backlog"] == 1


# --- chat summaries ---------------------------------------------------------------------


def chat(settings: Settings, n: int) -> str:
    """A conversation of ``n`` user/assistant pairs."""
    cid = new_conversation(settings)

    async def go(db: AsyncSession) -> None:
        for i in range(n):
            await store.append_message(db, cid, "user", f"question {i}")
            await store.append_message(db, cid, "assistant", f"answer {i}", state="complete")

    run_db(settings, go)
    return cid


def summarize(settings: Settings, cid: str) -> bool:
    async def go(db: AsyncSession) -> bool:
        client = AiClient(settings)
        try:
            return await summaries.summarize(db, client, settings, cid)
        finally:
            await client.close()

    return run_db(settings, go)


def test_summary_keeps_the_last_messages_verbatim(ai: Settings, fake_ai: FakeOpenAI) -> None:
    cid = chat(ai, 15)  # 30 messages
    fake_ai.script.append(Reply(content="They asked fifteen questions; all answered."))
    assert summarize(ai, cid) is True
    [row] = fetch(ai, "SELECT summary, summary_upto_seq FROM conversations")
    assert row.summary == "They asked fifteen questions; all answered."
    # 30 messages, the last 12 kept: seq 19 (a user message) is the first kept.
    assert row.summary_upto_seq == 18
    [request] = fake_ai.chat_requests
    assert request["model"] == "test-fast"
    assert "question 0" in request["messages"][1]["content"]
    assert "question 9" not in request["messages"][1]["content"]
    # Queued for search at once.
    [chunk] = fetch(ai, "SELECT content FROM embeddings WHERE source_kind = 'chat_summary'")
    assert "fifteen questions" in chunk.content

    async def built(db: AsyncSession) -> list[dict[str, Any]]:
        engine = create_engine(ai.database_url)
        client = AiClient(ai)
        state = TurnState(cid, "test-orchestrator", ai, create_session_factory(engine), client)
        try:
            return await loop.build_messages(db, state)
        finally:
            await client.close()
            await engine.dispose()

    messages = run_db(ai, built)
    assert "fifteen questions" in messages[0]["content"]
    assert [m["content"] for m in messages[1:3]] == ["question 9", "answer 9"]
    assert len(messages) == 1 + 12
    # Not again until enough new messages arrive.
    assert summarize(ai, cid) is False


def test_a_long_backlog_is_folded_in_parts(ai: Settings, fake_ai: FakeOpenAI) -> None:
    small = ai.model_copy(update={"ai_fast_context_tokens": 6_000})
    cid = chat(small, 1)

    async def long(db: AsyncSession) -> None:
        for i in range(60):
            role = "user" if i % 2 == 0 else "assistant"
            await store.append_message(db, cid, role, f"{i} " + "word " * 200, state="complete")

    run_db(small, long)
    fake_ai.script.extend([Reply(content="part one"), Reply(content="parts one and two")])
    assert summarize(small, cid) is True
    [first] = fetch(small, "SELECT summary_upto_seq FROM conversations")
    # Not everything before the last 12 fitted in one call.
    assert 4 <= first.summary_upto_seq < 62 - 12
    sent = fake_ai.chat_requests[0]["messages"][1]["content"]
    assert len(sent) < 6_000 * 3
    assert summarize(small, cid) is True
    [second] = fetch(small, "SELECT summary, summary_upto_seq FROM conversations")
    assert second.summary_upto_seq > first.summary_upto_seq
    # The second call carried the first summary forward.
    assert "part one" in fake_ai.chat_requests[1]["messages"][1]["content"]


def test_short_conversations_are_left_alone(ai: Settings, fake_ai: FakeOpenAI) -> None:
    cid = chat(ai, 6)
    assert summarize(ai, cid) is False
    assert fake_ai.chat_requests == []


def test_a_busy_conversation_is_skipped(ai: Settings, fake_ai: FakeOpenAI) -> None:
    cid = chat(ai, 15)

    async def go() -> bool:
        engine = create_engine(ai.database_url)
        try:
            async with engine.connect() as holder:
                await holder.execute(
                    text("SELECT pg_advisory_lock(:c, hashtext(:id))"), {"c": LOCK_CLASS, "id": cid}
                )
                async with create_session_factory(engine)() as db:
                    client = AiClient(ai)
                    try:
                        return await summaries.summarize(db, client, ai, cid)
                    finally:
                        await client.close()
        finally:
            await engine.dispose()

    assert asyncio.run(go()) is False
    assert fake_ai.chat_requests == []


def test_idle_conversations_are_found(ai: Settings) -> None:
    busy = chat(ai, 15)
    idle = chat(ai, 15)
    short = chat(ai, 3)
    execute(
        ai,
        "UPDATE conversations SET updated_at = now() - interval '2 hours' "
        "WHERE conversation_id IN (:a, :b)",
        a=idle,
        b=short,
    )
    found = run_db(ai, lambda db: summaries.idle_candidates(db, datetime.now(UTC)))
    assert found == [idle]
    assert busy not in found


def test_the_loop_queues_a_summary_when_history_overflows(
    ai: Settings, fake_ai: FakeOpenAI
) -> None:
    from tests.ai_helpers import turn

    cid = chat(ai, 1)

    async def long(db: AsyncSession) -> None:
        # About 2,000 tokens each by the chars/3 estimate: 40 of them do not
        # fit in a 32k context.
        for i in range(40):
            role = "user" if i % 2 == 0 else "assistant"
            await store.append_message(db, cid, role, f"{i} " + "word " * 1_200, state="complete")

    run_db(ai, long)
    fake_ai.script.append(Reply(text="ok"))
    turn(ai, cid, "and now?")
    [job] = fetch(ai, "SELECT kind, payload FROM jobs WHERE kind = 'chat_summarize'")
    assert job.payload == {"conversation_id": cid}
