"""Chunking, the embedding backlog (enqueue and embed), against the fake
embedder."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.ai.client import AiClient, AiFailed
from beacon.config import Settings
from beacon.db import create_engine, create_session_factory
from beacon.retrieval import chunk, embed_job, enqueue
from beacon.worker.registry import schedule
from tests.ai_helpers import add_event, execute
from tests.board_helpers import add_session, create, fetch, run_db
from tests.fakes.openai_server import FakeOpenAI
from tests.ledger_helpers import add, agent, make_project

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)

# --- chunking ---------------------------------------------------------------------------


def test_windows_cover_the_text_with_overlap() -> None:
    words = " ".join(f"word{i}" for i in range(600))  # ~4,500 characters
    pieces = chunk.windows(words, size=1_200, overlap=150)
    assert all(len(p) <= 1_200 for p in pieces)
    assert len(pieces) == 5
    # Cut at spaces: every piece is made of whole words.
    for piece in pieces:
        assert all(w.startswith("word") and w[4:].isdigit() for w in piece.split())
    # Consecutive pieces share their boundary.
    for first, second in zip(pieces, pieces[1:], strict=False):
        assert first.split()[-1] in second.split()[:30]
    # Nothing lost.
    seen = {w for p in pieces for w in p.split()}
    assert seen == set(words.split())


def test_windows_prefer_line_breaks_and_handle_edges() -> None:
    text = "\n".join("x" * 100 for _ in range(30))
    pieces = chunk.windows(text, size=1_200, overlap=150)
    assert all(not p.startswith("\n") and len(p) <= 1_200 for p in pieces)
    assert chunk.windows("   ") == []
    assert chunk.windows("short") == ["short"]
    # No break point at all: hard cuts, still bounded and progressing.
    assert all(len(p) <= 1_200 for p in chunk.windows("y" * 5_000))
    with pytest.raises(ValueError):
        chunk.windows("x", size=100, overlap=100)


def test_transcript_windows_have_a_header_and_skip_junk() -> None:
    turns: list[Any] = [
        {"role": "user", "text": "please fix the flaky test in beacon-v2"},
        {"role": "assistant", "text": "found it: a race in the runner"},
        "garbage",
        {"role": "user"},
        {"role": 5, "text": "x"},
    ]
    [window] = chunk.transcript_windows("beacon", "s1", turns)
    assert window.startswith("beacon > session s1\n")
    assert "user: please fix" in window and "assistant: found it" in window
    assert "garbage" not in window
    long = [{"role": "user", "text": "z " * 3_000}]
    assert all(len(w) <= chunk.WINDOW_CHARS for w in chunk.transcript_windows("p", "s", long))


# --- enqueue ----------------------------------------------------------------------------


def scan(settings: Settings) -> int:
    async def go(db: AsyncSession) -> int:
        return await enqueue.scan(db, settings)

    return run_db(settings, go)


def rows(settings: Settings) -> list[Any]:
    return fetch(
        settings,
        "SELECT source_kind, source_id, project_id, session_id, content, embedding, visibility "
        "FROM embeddings ORDER BY id",
    )


TURNS = [
    {"role": "user", "text": "deploy beacon-v2 to the staging box"},
    {"role": "assistant", "text": "deployed; the smoke test passed"},
]


def test_enqueue_finds_each_source_once(ai_settings: Settings) -> None:
    project_id = make_project(ai_settings, "demo")
    add_session(ai_settings, "s1", project_id=project_id)
    add_event(ai_settings, "s1", "done", transcript=TURNS)
    # The next event repeats the same tail: no new chunk.
    add_event(ai_settings, "s1", "still done", transcript=TURNS)
    create(ai_settings, title="Fix CI", brief="Make the build green.", project_id=project_id)
    writer = agent(ai_settings, project_id, "s2")
    add(ai_settings, writer, project_id, summary="we pin uv in CI")
    add(ai_settings, writer, project_id, summary="lan only detail", visibility="lan-only")
    execute(
        ai_settings,
        "INSERT INTO conversations (conversation_id, title, summary, summary_upto_seq, "
        "created_at, updated_at) VALUES ('c1', 'Deploys', 'We deployed beacon twice.', 4, "
        "now(), now())",
    )

    assert scan(ai_settings) == 4
    found = rows(ai_settings)
    kinds = sorted(r.source_kind for r in found)
    assert kinds == ["chat_summary", "ledger_entry", "task_result", "transcript_window"]
    window = next(r for r in found if r.source_kind == "transcript_window")
    assert window.content.startswith("demo > session s1")
    assert (window.project_id, window.session_id) == (project_id, "s1")
    assert all(r.embedding is None for r in found)
    ledger = next(r for r in found if r.source_kind == "ledger_entry")
    assert "we pin uv" in ledger.content and ledger.visibility == "shared"
    # lan-only never went to a cloud audience's embedder.
    assert not any("lan only detail" in r.content for r in found)

    # A second pass finds nothing new (cursors and SHA dedup).
    assert scan(ai_settings) == 0


def test_text_that_looks_like_a_secret_is_never_queued_for_embedding(
    ai_settings: Settings,
) -> None:
    # The chunks go to the embedding endpoint (possibly hosted) and are stored
    # for search_history, so a credential in a transcript must not reach either.
    project_id = make_project(ai_settings, "demo")
    add_session(ai_settings, "s1", project_id=project_id)
    leaked = [{"role": "user", "text": "run export DB_PASSWORD=hunter2hunter2 then deploy"}]
    add_event(ai_settings, "s1", "leak", transcript=leaked)
    create(ai_settings, title="Rotate", brief="token ghp_" + "a" * 36, project_id=project_id)
    create(ai_settings, title="Fix CI", brief="Make the build green.", project_id=project_id)

    scan(ai_settings)

    stored = " ".join(r.content for r in rows(ai_settings))
    assert "hunter2" not in stored and "ghp_" not in stored
    assert "Make the build green." in stored  # clean sources are unaffected


# A synthetic ~1.7 kB private key: longer than one chunk window, so the header
# and the footer land in different chunks.
PEM = (
    "-----BEGIN RSA PRIVATE KEY-----\n"
    + "\n".join("QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo" * 2 for _ in range(24))
    + "\n-----END RSA PRIVATE KEY-----"
)


def test_a_private_key_split_across_chunks_is_never_queued(ai_settings: Settings) -> None:
    assert len(PEM) > 1_600
    project_id = make_project(ai_settings, "demo")
    add_session(ai_settings, "s1", project_id=project_id)
    key_turns = [
        {"role": "user", "text": "here is the deploy key:\n" + PEM},
        {"role": "assistant", "text": "thanks, using it now"},
    ]
    add_event(ai_settings, "s1", "key", transcript=key_turns)

    scan(ai_settings)

    # Every chunk of the source goes, including the ones without the header.
    assert rows(ai_settings) == []


def test_a_key_value_pair_split_across_chunks_drops_the_whole_source(
    ai_settings: Settings,
) -> None:
    source = enqueue.Source(
        kind="task_result",
        source_id="t1",
        chunks=["export DB_PASSWORD=", "hunter2hunter2 && make deploy"],
        source_at=NOW,
    )

    async def go(db: AsyncSession) -> int:
        return await enqueue.add(db, source, NOW)

    assert run_db(ai_settings, go) == 0
    assert rows(ai_settings) == []


def test_a_body_only_key_fragment_is_never_queued(ai_settings: Settings) -> None:
    source = enqueue.Source(
        kind="task_result",
        source_id="t1",
        chunks=["QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo\n-----END OPENSSH PRIVATE KEY-----"],
        source_at=NOW,
    )

    async def go(db: AsyncSession) -> int:
        return await enqueue.add(db, source, NOW)

    assert run_db(ai_settings, go) == 0
    assert rows(ai_settings) == []


def test_a_changed_task_replaces_its_chunks(ai_settings: Settings) -> None:
    task_id = create(ai_settings, title="Fix CI", brief="Make the build green.")
    scan(ai_settings)
    execute(
        ai_settings,
        "UPDATE tasks SET result = 'pinned uv; green', updated_at = now() + interval '1 second' "
        "WHERE task_id = :t",
        t=task_id,
    )
    assert scan(ai_settings) == 1
    [row] = [r for r in rows(ai_settings) if r.source_kind == "task_result"]
    assert "Result: pinned uv; green" in row.content


def test_lan_audience_embeds_lan_entries(ai_settings: Settings) -> None:
    lan = ai_settings.model_copy(update={"ai_ledger_audience": "lan"})
    project_id = make_project(lan, "demo")
    add(lan, agent(lan, project_id), project_id, summary="lan detail", visibility="lan-only")
    scan(lan)
    assert any("lan detail" in r.content for r in rows(lan))


def test_jobs_are_scheduled_only_with_an_embed_model(ai_settings: Settings) -> None:
    for name in ("embed_enqueue", "embed_backlog"):
        assert schedule[name].when(ai_settings)
        assert not schedule[name].when(ai_settings.model_copy(update={"ai_embed_model": None}))
        assert not schedule[name].when(ai_settings.model_copy(update={"ai_base_url": None}))


# --- embedding --------------------------------------------------------------------------


def queue(settings: Settings, n: int) -> None:
    for i in range(n):
        execute(
            settings,
            "INSERT INTO embeddings (source_kind, source_id, chunk_no, content, content_sha256, "
            "source_at, created_at) VALUES ('task_result', :id, 0, :c, :sha, now(), now())",
            id=f"t{i}",
            c=f"chunk number {i}",
            sha=f"sha{i}",
        )


def drain(settings: Settings, max_batches: int = embed_job.MAX_BATCHES) -> int:
    async def go(db: AsyncSession) -> int:
        ai = AiClient(settings)
        try:
            return await embed_job.drain(db, ai, settings, max_batches)
        finally:
            await ai.close()

    return run_db(settings, go)


def backlog(settings: Settings) -> int:
    return run_db(settings, embed_job.backlog)


def test_the_backlog_drains(ai_settings: Settings, fake_ai: FakeOpenAI) -> None:
    prefixed = ai_settings.model_copy(update={"ai_embed_query_prefix": "Instruct: find\nQuery: "})
    queue(prefixed, 40)
    assert backlog(prefixed) == 40
    assert drain(prefixed) == 40
    assert backlog(prefixed) == 0
    # Two batches of at most 32, documents without the query prefix.
    assert [len(r["input"]) for r in fake_ai.embed_requests] == [32, 8]
    assert all(not t.startswith("Instruct") for r in fake_ai.embed_requests for t in r["input"])
    [row] = fetch(prefixed, "SELECT embed_model, embedded_at FROM embeddings LIMIT 1")
    assert row.embed_model == "test-embed" and row.embedded_at is not None


def test_a_wrong_dimension_fails_the_job_and_touches_nothing(
    ai_settings: Settings, fake_ai: FakeOpenAI
) -> None:
    fake_ai.dimensions = 768
    queue(ai_settings, 3)
    with pytest.raises(AiFailed, match="768 dimensions"):
        drain(ai_settings)
    assert backlog(ai_settings) == 3


def test_a_down_embedder_fails_the_job(ai_settings: Settings, fake_ai: FakeOpenAI) -> None:
    fake_ai.embed_down = True
    queue(ai_settings, 3)
    with pytest.raises(AiFailed):
        drain(ai_settings)
    assert backlog(ai_settings) == 3


def test_a_failure_after_a_batch_keeps_that_batch(
    ai_settings: Settings, fake_ai: FakeOpenAI, monkeypatch: pytest.MonkeyPatch
) -> None:
    queue(ai_settings, 40)
    real = AiClient.embed
    calls = 0

    async def flaky(self: AiClient, texts: list[str], *, query: bool = False) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise AiFailed("embedder fell over")
        return await real(self, texts, query=query)

    monkeypatch.setattr(AiClient, "embed", flaky)
    assert drain(ai_settings) == 32
    assert backlog(ai_settings) == 8


def test_two_workers_never_embed_the_same_row(ai_settings: Settings, fake_ai: FakeOpenAI) -> None:
    queue(ai_settings, 64)

    async def go() -> list[int]:
        engine = create_engine(ai_settings.database_url)
        factory = create_session_factory(engine)
        ai = AiClient(ai_settings)

        async def one() -> int:
            async with factory() as db:
                count = await embed_job.embed_batch(db, ai, ai_settings)
                # Hold the locks a moment, as a slow embedder would.
                await asyncio.sleep(0.2)
                await db.commit()
                return count

        try:
            return list(await asyncio.gather(one(), one()))
        finally:
            await ai.close()
            await engine.dispose()

    assert asyncio.run(go()) == [32, 32]
    texts = [t for r in fake_ai.embed_requests for t in r["input"]]
    assert len(texts) == 64 and len(set(texts)) == 64
    assert backlog(ai_settings) == 0


def test_cursor_skips_old_rows(ai_settings: Settings) -> None:
    add_session(ai_settings, "s1")
    add_event(ai_settings, "s1", "now", transcript=TURNS)
    scan(ai_settings)
    [cursor] = fetch(
        ai_settings,
        "SELECT last_seen_at FROM embed_cursors WHERE source_kind = 'transcript_window'",
    )
    assert cursor.last_seen_at is not None
    # An event received before the cursor (a late backfill) is not scanned.
    add_event(
        ai_settings,
        "s1",
        "old",
        transcript=[{"role": "user", "text": "older"}],
        ago=timedelta(hours=2),
    )
    assert scan(ai_settings) == 0
