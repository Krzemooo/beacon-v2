"""What the panel shows of a project's shared knowledge: the pages whose text
Beacon keeps, how far each is chunked and embedded, and a preview of the prompt
a delegate would get for a task, built by the same pack an assignment uses."""

from typing import Any

import pytest
from fastapi.testclient import TestClient

from beacon.board import directives
from beacon.config import Settings
from beacon.main import create_app
from beacon.retrieval import shared_view
from tests.board_helpers import create, fetch
from tests.fakes.fake_kb import FakeKb
from tests.fakes.openai_server import FakeOpenAI
from tests.kb_share_helpers import (
    CONVENTIONS,
    PRIVATE,
    SHARED_PAGE,
    embed_all,
    link,
    link_existing,
    poll,
    scan,
)
from tests.ledger_helpers import login, logout, s_headers, world

OTHER = "projects/other/00-Canonical/style"
TITLE = "Write unit tests for the importer"
BRIEF = "Cover the importer with pytest fixtures."


@pytest.fixture
def token(ai_client_app: TestClient) -> str:
    """A machine's token; project ``demo`` has its session ``s-1``."""
    return world(ai_client_app)


@pytest.fixture
def shared(ai_client_app: TestClient, ai_settings: Settings, token: str) -> TestClient:
    """``demo``'s KB has one shared and one private page; another project has a
    shared page. Chunked, not yet embedded. The client is logged in."""
    [row] = fetch(ai_settings, "SELECT project_id FROM projects WHERE slug = 'demo'")
    fake = FakeKb()
    fake.put_page(CONVENTIONS, SHARED_PAGE)
    fake.put_page(PRIVATE, "# Salary notes\n\nThe pytest fixtures budget is confidential.\n")
    fake.put_page(OTHER, SHARED_PAGE.replace("pytest", "nose"))
    link_existing(ai_settings, row.project_id, "projects/demo")
    link(ai_settings, "other", "projects/other")
    poll(ai_settings, fake.kb())
    scan(ai_settings)
    login(ai_client_app)
    return ai_client_app


def overview(client: TestClient, slug: str = "demo") -> dict[str, Any]:
    response = client.get(f"/api/projects/{slug}/knowledge")
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()
    return data


def page(client: TestClient, path: str) -> Any:
    return client.get("/api/projects/demo/knowledge/page", params={"path": path})


def preview(client: TestClient, title: str = TITLE, brief: str = BRIEF) -> Any:
    return client.post(
        "/api/projects/demo/knowledge/preview", json={"title": title, "brief": brief}
    )


# --- what is stored -----------------------------------------------------------------


def test_the_overview_lists_the_shared_pages_of_the_project_only(
    shared: TestClient, ai_settings: Settings
) -> None:
    data = overview(shared)
    [row] = data["pages"]
    assert row["path"] == CONVENTIONS
    assert row["title"] == "Test conventions"
    [stored] = fetch(
        ai_settings, f"SELECT length(shared_body) AS n FROM kb_pages WHERE path = '{CONVENTIONS}'"
    )
    assert row["chars"] == stored.n
    # The private page is counted, never listed; the other project's is not here at all.
    assert data["not_shared"] == 1
    assert "Salary" not in str(data) and "nose" not in str(data)
    assert data["embedding_enabled"] is True


def test_the_overview_says_how_far_the_embedding_got(
    shared: TestClient, ai_settings: Settings
) -> None:
    [row] = overview(shared)["pages"]
    assert row["chunks"] >= 1
    assert row["embedded"] == 0
    embed_all(ai_settings)
    [row] = overview(shared)["pages"]
    assert row["embedded"] == row["chunks"]


def test_a_project_without_shared_pages_has_an_empty_overview(shared: TestClient) -> None:
    assert shared.post("/api/projects", json={"slug": "empty", "name": "Empty"}).status_code == 201
    assert overview(shared, "empty") == {
        "embedding_enabled": True,
        "pages": [],
        "shared_total": 0,
        "not_shared": 0,
    }


def test_an_unknown_project_is_a_404(shared: TestClient) -> None:
    assert shared.get("/api/projects/nope/knowledge").status_code == 404


def test_a_page_shows_its_text_and_chunks(shared: TestClient, ai_settings: Settings) -> None:
    embed_all(ai_settings)
    response = page(shared, CONVENTIONS)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["title"] == "Test conventions"
    assert "Unit tests use pytest fixtures" in data["body"]
    [first] = data["chunks"]
    assert "Unit tests use pytest fixtures" in first["text"]
    assert first["embedded"] is True


@pytest.mark.parametrize("path", [PRIVATE, OTHER, "projects/demo/nothing-here"])
def test_only_a_shared_page_of_the_project_can_be_opened(shared: TestClient, path: str) -> None:
    response = page(shared, path)
    assert response.status_code == 404
    assert "Salary" not in response.text and "nose" not in response.text


def test_the_panel_login_is_required(shared: TestClient) -> None:
    logout(shared)
    assert shared.get("/api/projects/demo/knowledge").status_code == 401
    assert page(shared, CONVENTIONS).status_code == 401
    assert preview(shared).status_code == 401


def test_a_machine_token_is_not_the_panel(shared: TestClient, token: str) -> None:
    logout(shared)
    headers = s_headers(token)
    assert shared.get("/api/projects/demo/knowledge", headers=headers).status_code == 401
    assert (
        shared.get(
            "/api/projects/demo/knowledge/page", params={"path": CONVENTIONS}, headers=headers
        ).status_code
        == 401
    )
    assert (
        shared.post(
            "/api/projects/demo/knowledge/preview",
            json={"title": TITLE, "brief": BRIEF},
            headers=headers,
        ).status_code
        == 401
    )


# --- the example prompt -------------------------------------------------------------


def test_the_preview_is_the_prompt_the_delegate_would_get(
    shared: TestClient, ai_settings: Settings
) -> None:
    embed_all(ai_settings)
    response = preview(shared)
    assert response.status_code == 200, response.text
    data = response.json()
    assert [p["path"] for p in data["passages"]] == [CONVENTIONS]
    prompt = data["prompt"]
    assert TITLE in prompt and BRIEF in prompt
    assert directives.KNOWLEDGE_INTRO in prompt
    assert data["passages"][0]["text"] in prompt
    assert 0 < len(prompt) <= data["budget"]
    # Nothing of another project's or a private page.
    assert "Salary" not in prompt and "nose" not in prompt


def test_the_preview_before_anything_is_embedded_is_just_the_task(shared: TestClient) -> None:
    # No vectors yet, and the text side finds nothing for words the page lacks.
    response = preview(shared, "Zebra", "Giraffes in the savannah.")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["passages"] == []
    assert "Giraffes in the savannah." in data["prompt"]
    assert directives.KNOWLEDGE_INTRO not in data["prompt"]


def test_a_failing_embedder_gives_a_prompt_without_knowledge(
    shared: TestClient, ai_settings: Settings, fake_ai: FakeOpenAI
) -> None:
    embed_all(ai_settings)
    fake_ai.embed_down = True
    response = preview(shared)
    assert response.status_code == 200
    assert response.json()["passages"] == []


def test_without_an_embedding_model_there_is_nothing_to_preview(client: TestClient) -> None:
    login(client)
    assert client.post("/api/projects", json={"slug": "demo", "name": "demo"}).status_code == 201
    assert client.get("/api/projects/demo/knowledge").json()["embedding_enabled"] is False
    assert preview(client).status_code == 409


@pytest.mark.parametrize(
    ("title", "brief"), [("", BRIEF), (TITLE, ""), ("x" * 201, BRIEF), (TITLE, "x" * 6001)]
)
def test_the_preview_takes_what_a_task_takes(shared: TestClient, title: str, brief: str) -> None:
    assert preview(shared, title, brief).status_code == 422


def test_the_preview_shows_the_knowledge_an_assignment_would_carry(
    shared: TestClient, ai_settings: Settings
) -> None:
    embed_all(ai_settings)
    shown = "\n\n".join(p["text"] for p in preview(shared).json()["passages"])
    assert shown

    # The same title and brief, assigned for real (directives on).
    [row] = fetch(ai_settings, "SELECT project_id FROM projects WHERE slug = 'demo'")
    task_id = create(ai_settings, title=TITLE, brief=BRIEF, project_id=row.project_id)
    settings = ai_settings.model_copy(update={"directives_enabled": True})
    with TestClient(create_app(settings)) as on:
        login(on)
        response = on.post(f"/api/tasks/{task_id}/assign", json={"session_id": "s-1"})
        assert response.status_code == 200, response.text
    [directive] = fetch(ai_settings, "SELECT payload FROM directives WHERE kind = 'assign_task'")
    assert directive.payload["knowledge"] == shown


def test_the_list_of_pages_is_cut_at_a_limit(
    shared: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shared_view, "MAX_PAGES", 0)
    data = overview(shared)
    assert data["pages"] == []
    assert data["shared_total"] == 1
