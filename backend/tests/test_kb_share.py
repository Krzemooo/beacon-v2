"""A KB page marked ``visibility: shared`` is kept as text, chunked for
search and offered to a delegate with its task; no other page of the KB is.

The rule behind every test here: what reaches a hosted model (DeepSeek by
way of omp) must be safe to send to an API *always*, so the owner opts a
page in, page by page, and everything else of the KB stays out.
"""

import importlib.util
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.config import Settings
from beacon.kb import share
from beacon.main import create_app
from beacon.models import KbPage, Project
from beacon.retrieval import chunk, pack
from beacon.retrieval import enqueue as enq
from tests.board_helpers import add_session, create, fetch, run_db
from tests.conftest import PASSWORD
from tests.fakes.fake_kb import FakeKb
from tests.fakes.openai_server import FakeOpenAI
from tests.kb_share_helpers import (
    CONVENTIONS,
    NOW,
    PRIVATE,
    SHARED_PAGE,
    chunks,
    embed_all,
    knowledge,
    link,
    pages,
    poll,
    scan,
)
from tests.ledger_helpers import add, agent


@pytest.fixture
def fake() -> FakeKb:
    kb = FakeKb()
    kb.put_page(CONVENTIONS, SHARED_PAGE)
    kb.put_page(PRIVATE, "# Salary notes\n\nThe pytest fixtures budget is confidential.\n")
    return kb


# --- the rule: which pages keep their text ------------------------------------------


@pytest.mark.parametrize(
    ("front", "kind", "status", "kept"),
    [
        ({"visibility": "shared"}, "canonical", None, True),
        ({"visibility": " Shared "}, "other", None, True),
        ({}, "canonical", None, False),
        ({"visibility": "lan-only"}, "canonical", None, False),
        ({"visibility": "private"}, "canonical", None, False),
        ({"visibility": True}, "canonical", None, False),
        ({"visibility": ["shared"]}, "canonical", None, False),
        # A decision is guidance only while it is in force.
        ({"visibility": "shared"}, "adr", "accepted", True),
        ({"visibility": "shared"}, "adr", "proposed", False),
        ({"visibility": "shared"}, "adr", "superseded", False),
        ({"visibility": "shared"}, "adr", "rejected", False),
        ({"visibility": "shared"}, "adr", None, False),
    ],
)
def test_the_sharing_rule(front: dict[str, Any], kind: str, status: str | None, kept: bool) -> None:
    text = share.shared_text(front, "Body.\n", kind=kind, status=status, broken=False)
    assert (text is not None) is kept


def test_a_page_with_broken_front_matter_or_nothing_in_it_is_not_shared() -> None:
    front = {"visibility": "shared"}
    assert share.shared_text(front, "Body", kind="other", status=None, broken=True) is None
    assert share.shared_text(front, " \n ", kind="other", status=None, broken=False) is None


def test_a_page_with_a_credential_is_not_shared() -> None:
    body = "Deploy with export DB_PASSWORD=hunter2hunter2 first.\n"
    front = {"visibility": "shared"}
    assert share.shared_text(front, body, kind="other", status=None, broken=False) is None


def test_a_long_page_keeps_only_its_head() -> None:
    body = "word " * 10_000
    text = share.shared_text(
        {"visibility": "shared"}, body, kind="other", status=None, broken=False
    )
    assert text is not None and len(text) <= share.MAX_SHARED_CHARS
    assert body.startswith(text)


# --- the poller keeps (and forgets) the text ----------------------------------------


def test_the_poller_keeps_the_text_of_shared_pages_only(settings: Settings, fake: FakeKb) -> None:
    link(settings, "demo", "projects/demo")
    poll(settings, fake.kb())
    rows = pages(settings)
    assert rows[CONVENTIONS].shared_body is not None
    assert "pytest fixtures" in rows[CONVENTIONS].shared_body
    assert rows[CONVENTIONS].share_updated_at == NOW
    assert rows[PRIVATE].shared_body is None and rows[PRIVATE].share_updated_at is None


def test_pages_outside_a_linked_project_and_beacons_own_pages_are_never_kept(
    settings: Settings, fake: FakeKb
) -> None:
    fake.put_page("projects/other/notes", SHARED_PAGE)
    fake.put_page("projects/demo/80-Agents/digest", SHARED_PAGE)
    link(settings, "demo", "projects/demo")
    poll(settings, fake.kb())
    rows = pages(settings)
    assert rows["projects/other/notes"].shared_body is None
    assert rows["projects/demo/80-Agents/digest"].shared_body is None


def test_taking_the_mark_off_forgets_the_text(settings: Settings, fake: FakeKb) -> None:
    link(settings, "demo", "projects/demo")
    poll(settings, fake.kb())
    later = datetime(2026, 11, 29, tzinfo=UTC)
    fake.human_edit(CONVENTIONS, SHARED_PAGE.replace("shared", "lan-only"))
    poll(settings, fake.kb(), later)
    row = pages(settings)[CONVENTIONS]
    assert row.shared_body is None and row.share_updated_at == later


def test_an_adr_that_leaves_force_is_forgotten(settings: Settings) -> None:
    fake = FakeKb()
    adr = "projects/demo/30-Decisions/ADR-007-pool"
    page = "---\nvisibility: shared\nstatus: accepted\n---\n# ADR-007\n\nPool size is 8.\n"
    fake.put_page(adr, page)
    link(settings, "demo", "projects/demo")
    poll(settings, fake.kb())
    assert pages(settings)[adr].shared_body is not None
    fake.human_edit(adr, page.replace("accepted", "superseded"))
    poll(settings, fake.kb(), datetime(2026, 11, 29, tzinfo=UTC))
    assert pages(settings)[adr].shared_body is None


def test_a_page_read_before_sharing_existed_is_read_once_more(
    settings: Settings, fake: FakeKb
) -> None:
    # What a KB indexed by an older Beacon looks like: read, never judged.
    link(settings, "demo", "projects/demo")
    poll(settings, fake.kb())

    async def forget(db: AsyncSession) -> None:
        row = await db.get_one(KbPage, CONVENTIONS)
        row.shared_body = row.share_updated_at = None

    run_db(settings, forget)
    fake.reads.clear()
    poll(settings, fake.kb())
    assert fake.reads == [CONVENTIONS]
    assert pages(settings)[CONVENTIONS].shared_body is not None
    fake.reads.clear()
    poll(settings, fake.kb())
    assert fake.reads == []


def test_a_shared_page_that_is_not_kept_is_not_read_every_minute(settings: Settings) -> None:
    fake = FakeKb()
    leaky = "---\nvisibility: shared\n---\n# Deploy\n\nexport DB_PASSWORD=hunter2hunter2\n"
    fake.put_page("projects/demo/20-Research/deploy", leaky)
    link(settings, "demo", "projects/demo")
    poll(settings, fake.kb())
    assert pages(settings)["projects/demo/20-Research/deploy"].shared_body is None
    fake.reads.clear()
    poll(settings, fake.kb())
    assert fake.reads == []


def test_deleting_or_unlinking_forgets_the_text(settings: Settings, fake: FakeKb) -> None:
    demo = link(settings, "demo", "projects/demo")
    poll(settings, fake.kb())
    fake.delete_page(CONVENTIONS)
    later = datetime(2026, 11, 29, tzinfo=UTC)
    poll(settings, fake.kb(), later)
    assert pages(settings)[CONVENTIONS].shared_body is None

    fake.put_page(CONVENTIONS, SHARED_PAGE)
    poll(settings, fake.kb(), later)
    assert pages(settings)[CONVENTIONS].shared_body is not None

    async def unlink(db: AsyncSession) -> None:
        (await db.get_one(Project, demo)).kb_path = None

    run_db(settings, unlink)
    poll(settings, fake.kb(), later)
    assert pages(settings)[CONVENTIONS].shared_body is None


# --- the text becomes chunks --------------------------------------------------------


def test_enqueue_chunks_shared_pages_for_their_project(ai_settings: Settings, fake: FakeKb) -> None:
    demo = link(ai_settings, "demo", "projects/demo")
    poll(ai_settings, fake.kb())
    assert scan(ai_settings) == 1
    [row] = chunks(ai_settings)
    assert (row.source_id, row.project_id, row.visibility) == (CONVENTIONS, demo, "shared")
    assert row.content.startswith(f"demo > {CONVENTIONS} > Test conventions")
    assert "pytest fixtures" in row.content
    # Nothing new on the second pass.
    assert scan(ai_settings) == 0


def test_an_edited_page_replaces_its_chunks_and_an_unshared_one_loses_them(
    ai_settings: Settings, fake: FakeKb
) -> None:
    link(ai_settings, "demo", "projects/demo")
    poll(ai_settings, fake.kb())
    scan(ai_settings)

    later = datetime(2026, 11, 29, tzinfo=UTC)
    fake.human_edit(CONVENTIONS, SHARED_PAGE.replace("pytest fixtures", "hypothesis strategies"))
    poll(ai_settings, fake.kb(), later)
    scan(ai_settings)
    [row] = chunks(ai_settings)
    assert "hypothesis strategies" in row.content and "pytest fixtures" not in row.content

    fake.human_edit(CONVENTIONS, "# Test conventions\n\nNo longer shared.\n")
    poll(ai_settings, fake.kb(), datetime(2026, 11, 30, tzinfo=UTC))
    scan(ai_settings)
    assert chunks(ai_settings) == []


def test_nothing_is_queued_without_an_embedding_model(settings: Settings, fake: FakeKb) -> None:
    link(settings, "demo", "projects/demo")
    poll(settings, fake.kb())
    # The job is not even scheduled (see test_embeddings); the text just waits.
    assert pages(settings)[CONVENTIONS].shared_body is not None
    assert chunks(settings) == []


# --- the pack -----------------------------------------------------------------------


def prepared(settings: Settings, fake: FakeKb) -> str:
    demo = link(settings, "demo", "projects/demo")
    poll(settings, fake.kb())
    scan(settings)
    embed_all(settings)
    return demo


def test_the_pack_holds_the_shared_pages_that_fit_the_task(
    ai_settings: Settings, fake: FakeKb
) -> None:
    demo = prepared(ai_settings, fake)
    text = knowledge(ai_settings, demo, "write unit tests with pytest fixtures")
    assert text is not None
    assert "Unit tests use pytest fixtures" in text and CONVENTIONS in text
    assert "confidential" not in text and "Salary" not in text
    assert len(text) <= pack.MAX_CHARS


def test_the_pack_never_draws_on_anything_but_shared_pages(
    ai_settings: Settings, fake: FakeKb
) -> None:
    # Ledger entries, tasks and transcripts are embedded too (for the chat),
    # but a delegate on a hosted model gets none of them.
    demo = prepared(ai_settings, fake)
    add(
        ai_settings,
        agent(ai_settings, demo, "s2"),
        demo,
        summary="pytest fixtures live in conftest",
    )
    create(ai_settings, title="pytest fixtures", brief="pytest fixtures cleanup", project_id=demo)
    scan(ai_settings)
    embed_all(ai_settings)
    text = knowledge(ai_settings, demo, "pytest fixtures")
    assert text is not None
    assert "conftest" not in text and "cleanup" not in text


def test_the_pack_stays_inside_its_project(ai_settings: Settings, fake: FakeKb) -> None:
    fake.put_page("projects/other/00-Canonical/style", SHARED_PAGE.replace("pytest", "nose"))
    demo = link(ai_settings, "demo", "projects/demo")
    link(ai_settings, "other", "projects/other")
    poll(ai_settings, fake.kb())
    scan(ai_settings)
    embed_all(ai_settings)
    text = knowledge(ai_settings, demo, "unit tests nose fixtures")
    assert text is not None and "nose" not in text


def test_a_page_unshared_in_the_kb_leaves_the_pack_before_its_chunks_are_removed(
    ai_settings: Settings, fake: FakeKb
) -> None:
    demo = prepared(ai_settings, fake)
    fake.human_edit(CONVENTIONS, "# Test conventions\n\nPrivate now.\n")
    poll(ai_settings, fake.kb(), datetime(2026, 11, 29, tzinfo=UTC))
    # No scan yet: the chunks are still stored, but the search re-checks the page.
    assert len(chunks(ai_settings)) == 1
    assert knowledge(ai_settings, demo, "pytest fixtures") is None


def test_the_pack_is_cut_to_its_budget(ai_settings: Settings) -> None:
    fake = FakeKb()
    for i in range(6):
        body = f"# Rule {i}\n\n" + ("pytest fixtures rule. " * 100)
        fake.put_page(
            f"projects/demo/00-Canonical/rule-{i}", f"---\nvisibility: shared\n---\n{body}"
        )
    demo = prepared(ai_settings, fake)
    text = knowledge(ai_settings, demo, "pytest fixtures rule")
    assert text is not None and len(text) <= pack.MAX_CHARS


def test_no_shared_pages_means_no_pack(ai_settings: Settings) -> None:
    fake = FakeKb()
    fake.put_page(PRIVATE, "# Salary notes\n\npytest fixtures\n")
    demo = prepared(ai_settings, fake)
    assert knowledge(ai_settings, demo, "pytest fixtures") is None


def test_a_down_embedder_means_no_pack_not_an_error(
    ai_settings: Settings, fake: FakeKb, fake_ai: FakeOpenAI
) -> None:
    demo = prepared(ai_settings, fake)
    fake_ai.embed_down = True
    assert knowledge(ai_settings, demo, "pytest fixtures") is None


# --- reaching the delegate ----------------------------------------------------------


@pytest.fixture
def on(ai_settings: Settings) -> Any:
    settings = ai_settings.model_copy(update={"directives_enabled": True})
    with TestClient(create_app(settings)) as client:
        assert client.post("/api/auth/login", json={"password": PASSWORD}).status_code == 204
        yield client


def brief_payload(settings: Settings) -> dict[str, Any]:
    [row] = fetch(settings, "SELECT payload FROM directives WHERE kind = 'assign_task'")
    payload: dict[str, Any] = row.payload
    return payload


def test_assigning_a_task_puts_the_pack_in_its_brief(
    on: TestClient, ai_settings: Settings, fake: FakeKb
) -> None:
    demo = prepared(ai_settings, fake)
    add_session(ai_settings, "s1", project_id=demo)
    task_id = create(
        ai_settings,
        title="Add unit tests",
        brief="Write unit tests for the parser with pytest fixtures.",
        project_id=demo,
    )
    response = on.post(f"/api/tasks/{task_id}/assign", json={"session_id": "s1"})
    assert response.status_code == 200, response.text
    knowledge_text = brief_payload(ai_settings)["knowledge"]
    assert "Unit tests use pytest fixtures" in knowledge_text
    assert "Salary" not in knowledge_text


def test_a_task_without_a_project_uses_its_sessions_project(
    on: TestClient, ai_settings: Settings, fake: FakeKb
) -> None:
    demo = prepared(ai_settings, fake)
    add_session(ai_settings, "s1", project_id=demo)
    task_id = create(ai_settings, title="Tests", brief="Write unit tests with pytest fixtures.")
    assert on.post(f"/api/tasks/{task_id}/assign", json={"session_id": "s1"}).status_code == 200
    assert "pytest fixtures" in brief_payload(ai_settings)["knowledge"]


def test_a_failing_embedder_never_blocks_an_assignment(
    on: TestClient, ai_settings: Settings, fake: FakeKb, fake_ai: FakeOpenAI
) -> None:
    demo = prepared(ai_settings, fake)
    fake_ai.embed_down = True
    add_session(ai_settings, "s1", project_id=demo)
    task_id = create(
        ai_settings, title="Tests", brief="Write unit tests with pytest fixtures.", project_id=demo
    )
    assert on.post(f"/api/tasks/{task_id}/assign", json={"session_id": "s1"}).status_code == 200
    assert brief_payload(ai_settings)["knowledge"] is None


# --- how the pack finds and cuts passages -------------------------------------------


def test_a_kb_chunk_is_small_enough_to_be_handed_over_whole() -> None:
    pieces = chunk.kb_chunks("demo", "projects/demo/00-Canonical/x", "X", "word " * 2_000)
    assert len(pieces) > 3
    assert all(len(piece) <= chunk.KB_WINDOW_CHARS for piece in pieces)
    assert all(piece.startswith("demo > projects/demo/00-Canonical/x > X\n") for piece in pieces)


def test_a_long_page_is_handed_over_in_whole_passages(ai_settings: Settings) -> None:
    fake = FakeKb()
    rules = "\n".join(f"Rule {i}: always keep the thing number {i} tidy." for i in range(80))
    fake.put_page(CONVENTIONS, f"---\nvisibility: shared\n---\n# Rules\n\n{rules}\n")
    demo = prepared(ai_settings, fake)
    text = knowledge(ai_settings, demo, "rules about keeping the thing tidy")
    assert text is not None
    assert "…" not in text
    assert all(len(passage) <= pack.PASSAGE_CHARS for passage in text.split("\n\n"))


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Write unit tests for the parser", "write or unit or tests or parser"),
        ("pytest PYTEST Pytest", "pytest"),
        # Operators and punctuation are not passed on; short words are noise.
        ('-secret "or" not: a$b (x) tests', "secret or tests"),
        ("a b c", ""),
        ("", ""),
    ],
)
def test_the_text_query_is_any_of_the_longer_words(query: str, expected: str) -> None:
    assert pack.text_query(query) == expected


def test_the_text_query_is_bounded() -> None:
    words = " ".join(f"word{i:03}" for i in range(200))
    assert len(pack.text_query(words).split(" or ")) == pack.MAX_TERMS


def test_a_long_brief_still_gets_the_full_text_match(
    ai_settings: Settings, fake_ai: FakeOpenAI
) -> None:
    # Page A is the nearest vector; page B is a little further but is the one
    # that talks about what the brief names. With "all words" semantics the
    # long brief would match no chunk by text and A would win on vectors alone.
    fake_ai.seeded = {
        "QKEY": [1.0, 0.0],
        "AKEY": [1.0, 0.0],
        "BKEY": [0.9, 0.4359],
    }
    fake = FakeKb()
    head = "---\nvisibility: shared\n---\n"
    fake.put_page("projects/demo/00-Canonical/alpha", f"{head}# Alpha\n\nAKEY covers branch names.")
    fake.put_page(
        "projects/demo/00-Canonical/beta", f"{head}# Beta\n\nBKEY says idempotency of retries."
    )
    demo = prepared(ai_settings, fake)
    text = knowledge(ai_settings, demo, "QKEY design the idempotency of retries for the importer")
    assert text is not None
    assert text.index("BKEY") < text.index("AKEY")


def test_a_very_long_path_cannot_make_a_chunk_larger_than_its_window() -> None:
    path = "projects/demo/" + "deeply/nested/" * 30 + "page"
    pieces = chunk.kb_chunks("demo", path, "T" * 300, "word " * 1_000)
    assert pieces and all(len(piece) <= chunk.KB_WINDOW_CHARS for piece in pieces)


def test_pages_imported_in_the_old_window_size_are_cut_again(ai_settings: Settings) -> None:
    # The state 0021 finds: a shared page whose chunks are 1,200 characters.
    spec = importlib.util.spec_from_file_location(
        "rechunk", Path(__file__).parents[1] / "migrations/versions/0021_rechunk_shared_pages.py"
    )
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    fake = FakeKb()
    rules = "\n".join(f"Rule {i}: always keep the thing number {i} tidy." for i in range(80))
    fake.put_page(CONVENTIONS, f"---\nvisibility: shared\n---\n# Rules\n\n{rules}\n")
    link(ai_settings, "demo", "projects/demo")
    poll(ai_settings, fake.kb())
    scan(ai_settings)
    old = [row.content for row in chunks(ai_settings)]
    run_db(ai_settings, lambda db: db.execute(text("DELETE FROM embeddings")))

    async def old_size(db: AsyncSession) -> None:
        page = await db.get_one(KbPage, CONVENTIONS)
        assert page.shared_body is not None
        source = enq.Source(
            kind="kb_page",
            source_id=CONVENTIONS,
            chunks=chunk.with_header("demo > x", page.shared_body, chunk.WINDOW_CHARS),
            source_at=NOW,
            visibility="shared",
            replace=True,
        )
        await enq.add(db, source, NOW)

    run_db(ai_settings, old_size)
    assert any(len(row.content) > chunk.KB_WINDOW_CHARS for row in chunks(ai_settings))

    async def migrate(db: AsyncSession) -> None:
        await db.execute(text(migration.RECHUNK_SQL))

    run_db(ai_settings, migrate)
    scan(ai_settings)
    now = chunks(ai_settings)
    assert now and all(len(row.content) <= chunk.KB_WINDOW_CHARS for row in now)
    assert len(old) == len(now)
