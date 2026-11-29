"""Conversations and messages: the tables and the CRUD routes."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.ai import store
from beacon.clock import utcnow
from beacon.config import Settings
from beacon.models import ChatMessage
from tests.board_helpers import fetch, run_db


def _conversation(settings: Settings) -> str:
    async def go(db: AsyncSession) -> str:
        return (await store.create_conversation(db, "Test")).conversation_id

    return run_db(settings, go)


def test_routes_need_login(client: TestClient) -> None:
    assert client.get("/api/chat/conversations").status_code == 401
    assert client.post("/api/chat/conversations", json={}).status_code == 401
    assert client.get("/api/chat/conversations/x").status_code == 401


def test_create_list_get_rename_archive(user_client: TestClient) -> None:
    created = user_client.post("/api/chat/conversations", json={"title": " Triage "})
    assert created.status_code == 201
    conversation = created.json()
    assert conversation["title"] == "Triage"
    assert conversation["model"] is None
    cid = conversation["conversation_id"]

    untitled = user_client.post("/api/chat/conversations", json={}).json()
    assert untitled["title"] == store.DEFAULT_TITLE

    listed = user_client.get("/api/chat/conversations").json()
    # Newest first.
    assert [c["conversation_id"] for c in listed] == [untitled["conversation_id"], cid]

    detail = user_client.get(f"/api/chat/conversations/{cid}").json()
    assert detail["messages"] == []
    assert detail["proposals"] == []

    renamed = user_client.patch(f"/api/chat/conversations/{cid}", json={"title": "Renamed"})
    assert renamed.json()["title"] == "Renamed"

    assert user_client.delete(f"/api/chat/conversations/{cid}").status_code == 204
    listed = user_client.get("/api/chat/conversations").json()
    assert [c["conversation_id"] for c in listed] == [untitled["conversation_id"]]
    # Archived, not gone.
    assert user_client.get(f"/api/chat/conversations/{cid}").json()["archived_at"] is not None


def test_unknown_conversation_is_404(user_client: TestClient) -> None:
    assert user_client.get("/api/chat/conversations/nope").status_code == 404
    assert user_client.patch("/api/chat/conversations/nope", json={}).status_code == 404


def test_extra_fields_are_refused(user_client: TestClient) -> None:
    response = user_client.post("/api/chat/conversations", json={"summary": "x"})
    assert response.status_code == 422


def test_model_must_be_offered(ai_client_app: TestClient) -> None:
    cid = ai_client_app.post("/api/chat/conversations", json={}).json()["conversation_id"]
    url = f"/api/chat/conversations/{cid}"
    assert ai_client_app.patch(url, json={"model": "test-strong"}).json()["model"] == "test-strong"
    assert ai_client_app.patch(url, json={"model": "gpt-unknown"}).status_code == 422
    assert ai_client_app.patch(url, json={"model": None}).json()["model"] is None


def test_without_ai_no_model_can_be_chosen(user_client: TestClient) -> None:
    response = user_client.post("/api/chat/conversations", json={"model": "anything"})
    assert response.status_code == 422
    assert "not configured" in response.json()["detail"]


def test_messages_get_consecutive_seq(settings: Settings) -> None:
    cid = _conversation(settings)

    async def go(db: AsyncSession) -> list[int]:
        first = await store.append_message(db, cid, "user", "hello")
        second = await store.append_message(db, cid, "assistant", "hi", model="m")
        return [first.seq, second.seq]

    assert run_db(settings, go) == [1, 2]


def test_seq_is_unique_per_conversation(settings: Settings) -> None:
    cid = _conversation(settings)
    run_db(settings, lambda db: store.append_message(db, cid, "user", "one"))

    async def duplicate(db: AsyncSession) -> None:
        db.add(
            ChatMessage(
                message_id="dup",
                conversation_id=cid,
                seq=1,
                role="user",
                content="two",
                created_at=utcnow(),
            )
        )
        await db.flush()

    with pytest.raises(IntegrityError):
        run_db(settings, duplicate)


def test_deleting_a_conversation_cascades(settings: Settings) -> None:
    cid = _conversation(settings)
    run_db(settings, lambda db: store.append_message(db, cid, "user", "hello"))

    async def delete(db: AsyncSession) -> int:
        await db.execute(text("DELETE FROM conversations WHERE conversation_id = :c"), {"c": cid})
        return int(await db.scalar(select(func.count()).select_from(ChatMessage)) or 0)

    assert run_db(settings, delete) == 0


def test_unknown_role_is_refused_by_the_database(settings: Settings) -> None:
    cid = _conversation(settings)
    with pytest.raises(IntegrityError):
        run_db(settings, lambda db: store.append_message(db, cid, "system", "be evil"))
    assert fetch(settings, "SELECT count(*) AS n FROM messages")[0].n == 0
