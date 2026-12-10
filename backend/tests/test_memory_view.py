"""What the panel shows of a project's retrieval memory: how much Beacon keeps
(the inventory), every stored chunk with the reasons search would skip it, one
chunk in full, and the search the chat's ``search_history`` tool runs."""

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.config import Settings
from beacon.ledger.schema import new_ulid
from beacon.models import EMBED_DIMENSIONS, EMBED_SOURCE_KINDS
from beacon.retrieval import memory_view, search
from tests.ai_helpers import execute
from tests.board_helpers import add_session, create, fetch, run_db
from tests.ledger_helpers import add, agent, logout, make_project

BASE = "/api/projects/demo/knowledge"
SHARED_PAGE = "projects/demo/conventions"
PRIVATE_PAGE = "projects/demo/salaries"
# Every chunk of the seed carries this word, so one full-text query finds them all.
WORD = "zebra"
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


@dataclass(frozen=True)
class _Chunk:
    kind: str
    source_id: str
    project_id: str | None
    content: str
    session_id: str | None
    visibility: str | None
    embedded: bool


def chunk(
    settings: Settings,
    kind: str,
    source_id: str,
    project_id: str | None,
    content: str,
    *,
    session_id: str | None = None,
    visibility: str | None = None,
    embedded: bool = False,
) -> int:
    """Store one chunk the way the enqueue job does; returns its id."""
    row = _Chunk(kind, source_id, project_id, content, session_id, visibility, embedded)
    return run_db(settings, lambda db: _insert(db, row))


async def _insert(db: AsyncSession, c: _Chunk) -> int:
    vector = "[" + ",".join(["0.1"] * EMBED_DIMENSIONS) + "]" if c.embedded else None
    new_id = await db.scalar(
        text(
            "INSERT INTO embeddings (source_kind, source_id, chunk_no, project_id, session_id, "
            "visibility, content, content_sha256, embedding, source_at, created_at) "
            "VALUES (:kind, :source_id, 0, :project_id, :session_id, :visibility, "
            ":content, :sha, CAST(:vector AS vector), :at, :at) RETURNING id"
        ),
        {
            "kind": c.kind,
            "source_id": c.source_id,
            "project_id": c.project_id,
            "session_id": c.session_id,
            "visibility": c.visibility,
            "content": c.content,
            "sha": hashlib.sha256(c.content.encode()).hexdigest(),
            "vector": vector,
            "at": NOW,
        },
    )
    assert isinstance(new_id, int)
    return new_id


def kb_page(settings: Settings, path: str, project_id: str, shared_body: str | None) -> None:
    execute(
        settings,
        "INSERT INTO kb_pages (path, project_id, last_modified, size, seen_at, shared_body) "
        "VALUES (:path, :pid, 1, 10, now(), :body)",
        path=path,
        pid=project_id,
        body=shared_body,
    )


@dataclass(frozen=True)
class Seed:
    demo: str
    other: str
    # Chunk ids by what they are.
    ids: dict[str, int]
    ledger_ids: dict[str, str]


@pytest.fixture
def seed(settings: Settings) -> Seed:
    """Project ``demo`` with two sessions, a task, four ledger entries (one
    retracted, one from a quarantined session, one ``lan-only`` that a cloud
    chat may not read), a shared and a no-longer-shared KB page, and a chunk of
    each; plus a chunk of another project and a chat summary of none."""
    demo = make_project(settings, "demo")
    other = make_project(settings, "other")
    # Entries of every visibility need a reader that may write them all.
    lan = settings.model_copy(update={"ai_ledger_audience": "lan"})
    s1 = agent(lan, demo, "s1")
    quarantined = agent(lan, demo, "s-q", machine_id="m2")
    add_session(settings, "s-other", project_id=other)
    task_id = create(settings, project_id=demo)

    ledger_ids = {name: new_ulid() for name in ("plain", "retracted", "quarantined", "lan")}
    add(lan, s1, demo, id=ledger_ids["plain"], summary="plain finding", visibility="shared")
    add(lan, s1, demo, id=ledger_ids["retracted"], summary="withdrawn", visibility="shared")
    add(lan, quarantined, demo, id=ledger_ids["quarantined"], summary="from s-q")
    add(lan, s1, demo, id=ledger_ids["lan"], summary="lan only", visibility="lan-only")
    execute(
        settings,
        "INSERT INTO ledger_retracted (project_id, entry_id, retraction_seq, by_actor_kind) "
        "VALUES (:pid, :eid, 99, 'human')",
        pid=demo,
        eid=ledger_ids["retracted"],
    )
    execute(
        settings,
        "INSERT INTO ledger_quarantine (quarantine_id, project_id, source_kind, source_id, "
        "reason, created_at) VALUES ('q1', :pid, 'session', 's-q', 'test', now())",
        pid=demo,
    )
    kb_page(settings, SHARED_PAGE, demo, "Use pytest.")
    kb_page(settings, PRIVATE_PAGE, demo, None)

    ids = {
        "transcript": chunk(
            settings,
            "transcript_window",
            "event-1",
            demo,
            f"{WORD} the rollout broke because the migration locked the table",
            session_id="s1",
            embedded=True,
        ),
        "task": chunk(settings, "task_result", task_id, demo, f"{WORD} task done"),
        "shared_page": chunk(settings, "kb_page", SHARED_PAGE, demo, f"{WORD} use pytest"),
        "private_page": chunk(settings, "kb_page", PRIVATE_PAGE, demo, f"{WORD} salaries"),
        "other": chunk(
            settings, "transcript_window", "event-2", other, f"{WORD} other project", embedded=True
        ),
        "summary": chunk(settings, "chat_summary", "conv-1", None, f"{WORD} a chat summary"),
    }
    for name, visibility in [
        ("plain", "shared"),
        ("retracted", "shared"),
        ("quarantined", "shared"),
        ("lan", "lan-only"),
    ]:
        ids[name] = chunk(
            settings,
            "ledger_entry",
            ledger_ids[name],
            demo,
            f"{WORD} ledger {name}",
            session_id="s-q" if name == "quarantined" else "s1",
            visibility=visibility,
        )
    return Seed(demo=demo, other=other, ids=ids, ledger_ids=ledger_ids)


@pytest.fixture
def panel(user_client: TestClient, seed: Seed) -> TestClient:
    return user_client


def memory(client: TestClient, **params: Any) -> dict[str, Any]:
    response = client.get(f"{BASE}/memory", params=params)
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()
    return data


def all_chunks(client: TestClient, **params: Any) -> list[dict[str, Any]]:
    return list(memory(client, **params)["chunks"])


# --- the inventory ------------------------------------------------------------------


def test_the_inventory_counts_what_beacon_keeps_for_the_project(panel: TestClient) -> None:
    response = panel.get(f"{BASE}/inventory")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["embedding_enabled"] is False
    assert data["sessions"]["total"] == 2
    assert data["sessions"]["last_seen_at"] is not None
    assert data["tasks"] == {"by_status": {"queued": 1}}
    assert data["ledger"] == {"by_visibility": {"shared": 3, "lan-only": 1}, "retracted": 1}
    assert data["kb_pages"] == {"shared": 1, "not_shared": 1}
    by_kind = {row["kind"]: row for row in data["memory"]}
    # The other project's chunk and the chat summary (no project) are not here.
    assert {
        k: (r["total"], r["embedded"], r["pending"], r["skipped"]) for k, r in by_kind.items()
    } == {
        "transcript_window": (1, 1, 0, 0),
        "task_result": (1, 0, 1, 0),
        # Retracted, quarantined and outside the cloud audience.
        "ledger_entry": (4, 0, 4, 3),
        # The page that is no longer shared.
        "kb_page": (2, 0, 2, 1),
    }
    assert datetime.fromisoformat(by_kind["kb_page"]["newest_at"]) == NOW
    assert data["memory_without_project"] == 1


def test_an_empty_project_has_an_empty_inventory(panel: TestClient) -> None:
    assert panel.post("/api/projects", json={"slug": "empty", "name": "Empty"}).status_code == 201
    response = panel.get("/api/projects/empty/knowledge/inventory")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["sessions"] == {"total": 0, "last_seen_at": None}
    assert data["tasks"] == {"by_status": {}}
    assert data["ledger"] == {"by_visibility": {}, "retracted": 0}
    assert data["kb_pages"] == {"shared": 0, "not_shared": 0}
    assert data["memory"] == []


def test_an_unknown_project_is_a_404(panel: TestClient) -> None:
    assert panel.get("/api/projects/nope/knowledge/inventory").status_code == 404
    assert panel.get("/api/projects/nope/knowledge/memory").status_code == 404


# --- the memory browser -------------------------------------------------------------


def test_the_memory_lists_the_projects_chunks_newest_first(panel: TestClient, seed: Seed) -> None:
    data = memory(panel)
    ids = [c["id"] for c in data["chunks"]]
    assert ids == sorted(ids, reverse=True)
    assert set(ids) == {i for n, i in seed.ids.items() if n not in ("other", "summary")}
    assert data["next_before"] is None
    [transcript] = [c for c in data["chunks"] if c["id"] == seed.ids["transcript"]]
    assert transcript["kind"] == "transcript_window"
    assert transcript["session_id"] == "s1"
    assert transcript["embedded"] is True
    assert transcript["preview"].startswith(f"{WORD} the rollout broke")


def test_the_memory_is_paged_by_id(
    panel: TestClient, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(memory_view, "PAGE_SIZE", 5)
    first = memory(panel)
    assert len(first["chunks"]) == 5
    assert first["next_before"] == first["chunks"][-1]["id"]
    second = memory(panel, before=first["next_before"])
    assert second["next_before"] is None
    shown = [c["id"] for c in first["chunks"] + second["chunks"]]
    assert len(shown) == len(set(shown)) == 8
    assert shown == sorted(shown, reverse=True)


def test_the_memory_can_be_filtered_by_kind(panel: TestClient, seed: Seed) -> None:
    chunks = all_chunks(panel, kind="ledger_entry")
    assert {c["id"] for c in chunks} == {seed.ids[n] for n in seed.ledger_ids}
    assert {c["visibility"] for c in chunks} == {"shared", "lan-only"}


def test_the_memory_can_be_filtered_by_several_kinds(panel: TestClient, seed: Seed) -> None:
    chunks = all_chunks(panel, kind=["task_result", "kb_page"])
    assert {c["id"] for c in chunks} == {
        seed.ids["task"],
        seed.ids["shared_page"],
        seed.ids["private_page"],
    }


def test_an_unknown_kind_is_refused(panel: TestClient) -> None:
    assert panel.get(f"{BASE}/memory", params={"kind": "events"}).status_code == 422
    response = panel.post(f"{BASE}/memory/search", json={"q": WORD, "kinds": ["events"]})
    assert response.status_code == 422


def test_at_most_five_kinds_can_be_asked_for(panel: TestClient) -> None:
    response = panel.get(f"{BASE}/memory", params={"kind": ["task_result"] * 6})
    assert response.status_code == 422


def test_the_memory_can_be_filtered_by_what_search_skips(panel: TestClient, seed: Seed) -> None:
    skipped = {seed.ids[n] for n in ("private_page", "retracted", "quarantined", "lan")}
    assert {c["id"] for c in all_chunks(panel, skipped=True)} == skipped
    found = {c["id"] for c in all_chunks(panel, skipped=False)}
    assert found == {seed.ids[n] for n in ("transcript", "task", "shared_page", "plain")}
    # The filter and the badge agree.
    assert all(c["excluded"] for c in all_chunks(panel, skipped=True))
    assert not any(c["excluded"] for c in all_chunks(panel, skipped=False))


def test_the_memory_can_be_filtered_by_embedding(panel: TestClient, seed: Seed) -> None:
    assert [c["id"] for c in all_chunks(panel, embedded=True)] == [seed.ids["transcript"]]
    waiting = {c["id"] for c in all_chunks(panel, embedded=False)}
    assert seed.ids["transcript"] not in waiting
    assert len(waiting) == 7


def test_the_memory_can_be_filtered_by_age(
    panel: TestClient, seed: Seed, settings: Settings
) -> None:
    execute(
        settings,
        "UPDATE embeddings SET source_at = :at WHERE id = :id",
        at=NOW - timedelta(days=30),
        id=seed.ids["task"],
    )
    since = (NOW - timedelta(days=1)).isoformat()
    recent = {c["id"] for c in all_chunks(panel, since=since)}
    assert seed.ids["task"] not in recent
    assert len(recent) == 7
    old = (NOW - timedelta(days=31)).isoformat()
    assert len(all_chunks(panel, since=old)) == 8
    # A time without its zone is ambiguous: refused.
    naive = (NOW - timedelta(days=1)).replace(tzinfo=None).isoformat()
    assert panel.get(f"{BASE}/memory", params={"since": naive}).status_code == 422


def test_the_filters_combine_with_paging(
    panel: TestClient, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(memory_view, "PAGE_SIZE", 2)
    params: dict[str, Any] = {"kind": ["ledger_entry", "kb_page"], "skipped": True}
    first = memory(panel, **params)
    assert len(first["chunks"]) == 2
    second = memory(panel, **params, before=first["next_before"])
    assert second["next_before"] is None
    shown = [c["id"] for c in first["chunks"] + second["chunks"]]
    assert shown == sorted(shown, reverse=True)
    assert set(shown) == {seed.ids[n] for n in ("private_page", "retracted", "quarantined", "lan")}


def test_each_chunk_says_why_search_would_skip_it(panel: TestClient, seed: Seed) -> None:
    excluded = {c["id"]: c["excluded"] for c in all_chunks(panel)}
    assert excluded == {
        seed.ids["transcript"]: [],
        seed.ids["task"]: [],
        seed.ids["shared_page"]: [],
        seed.ids["private_page"]: ["not_shared"],
        seed.ids["plain"]: [],
        seed.ids["retracted"]: ["retracted"],
        seed.ids["quarantined"]: ["quarantined"],
        # The default audience is the cloud one: it reads shared entries only.
        seed.ids["lan"]: ["audience"],
    }


def test_the_flags_match_what_search_finds(
    panel: TestClient, seed: Seed, settings: Settings
) -> None:
    """The view and the search share their predicates: exactly the chunks with
    no reason to be skipped are found."""
    found = run_db(
        settings,
        lambda db: search.search(db, None, settings, WORD, project_id=seed.demo),
    )
    assert {h.id for h in found.hits} == {c["id"] for c in all_chunks(panel) if not c["excluded"]}


# --- one chunk ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("transcript", {"kind": "session", "ref": "s1"}),
        ("shared_page", {"kind": "kb_page", "ref": SHARED_PAGE}),
    ],
)
def test_a_chunk_shows_its_text_and_where_it_came_from(
    panel: TestClient, seed: Seed, name: str, source: dict[str, str]
) -> None:
    response = panel.get(f"{BASE}/memory/{seed.ids[name]}")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["content"].startswith(WORD)
    assert data["truncated"] is False
    assert data["source"] == source
    assert data["excluded"] == []
    assert "preview" not in data


def test_a_ledger_chunk_points_at_its_entry(panel: TestClient, seed: Seed) -> None:
    data = panel.get(f"{BASE}/memory/{seed.ids['retracted']}").json()
    assert data["source"] == {"kind": "ledger", "ref": seed.ledger_ids["retracted"]}
    assert data["excluded"] == ["retracted"]


def test_a_task_chunk_points_at_its_task(panel: TestClient, seed: Seed) -> None:
    data = panel.get(f"{BASE}/memory/{seed.ids['task']}").json()
    assert data["source"]["kind"] == "task"
    assert data["source"]["ref"] == data["source_id"]


@pytest.mark.parametrize("name", ["other", "summary"])
def test_only_a_chunk_of_the_project_can_be_opened(
    panel: TestClient, seed: Seed, name: str
) -> None:
    response = panel.get(f"{BASE}/memory/{seed.ids[name]}")
    assert response.status_code == 404
    assert WORD not in response.text


def test_a_long_chunk_is_cut(panel: TestClient, seed: Seed, settings: Settings) -> None:
    long_id = chunk(settings, "task_result", "t-long", seed.demo, "x" * 9_000)
    data = panel.get(f"{BASE}/memory/{long_id}").json()
    assert len(data["content"]) == memory_view.MAX_CONTENT_CHARS
    assert data["truncated"] is True
    [listed] = [c for c in all_chunks(panel) if c["id"] == long_id]
    assert len(listed["preview"]) == memory_view.PREVIEW_CHARS


# --- the search tester --------------------------------------------------------------


def test_the_search_runs_on_full_text_without_an_embedding_model(
    panel: TestClient, seed: Seed
) -> None:
    response = panel.post(f"{BASE}/memory/search", json={"q": "rollout migration"})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["mode"] == "text_only"
    assert data["note"] is not None
    [hit] = data["hits"]
    assert hit["id"] == seed.ids["transcript"]
    assert hit["kind"] == "transcript_window"
    assert hit["session_id"] == "s1"
    assert "rollout broke" in hit["content"]
    assert hit["truncated"] is False
    assert hit["score"] > 0


def test_the_search_skips_what_the_chat_would_not_see(panel: TestClient, seed: Seed) -> None:
    hits = panel.post(f"{BASE}/memory/search", json={"q": WORD}).json()["hits"]
    shown = {h["id"] for h in hits}
    assert seed.ids["other"] not in shown
    assert seed.ids["lan"] not in shown and seed.ids["private_page"] not in shown


def test_the_search_can_be_limited_to_kinds(panel: TestClient, seed: Seed) -> None:
    response = panel.post(f"{BASE}/memory/search", json={"q": WORD, "kinds": ["kb_page"]})
    assert [h["id"] for h in response.json()["hits"]] == [seed.ids["shared_page"]]


@pytest.mark.parametrize("q", ["", "x" * 501])
def test_the_query_is_bounded(panel: TestClient, q: str) -> None:
    assert panel.post(f"{BASE}/memory/search", json={"q": q}).status_code == 422


def test_the_panel_login_is_required(panel: TestClient, seed: Seed) -> None:
    logout(panel)
    assert panel.get(f"{BASE}/inventory").status_code == 401
    assert panel.get(f"{BASE}/memory").status_code == 401
    assert panel.get(f"{BASE}/memory/{seed.ids['transcript']}").status_code == 401
    assert panel.post(f"{BASE}/memory/search", json={"q": WORD}).status_code == 401


def test_the_last_activity_is_the_newest_session(
    panel: TestClient, seed: Seed, settings: Settings
) -> None:
    add_session(settings, "s-old", project_id=seed.demo, seen_ago=timedelta(days=3))
    [newest] = fetch(
        settings, "SELECT last_event_received_at AS at FROM sessions WHERE session_id = 's-q'"
    )
    data = panel.get(f"{BASE}/inventory").json()
    assert data["sessions"]["total"] == 3
    assert datetime.fromisoformat(data["sessions"]["last_seen_at"]) == newest.at


def test_the_memory_kinds_are_the_stored_ones() -> None:
    assert list(memory_view.MEMORY_KINDS) == EMBED_SOURCE_KINDS
