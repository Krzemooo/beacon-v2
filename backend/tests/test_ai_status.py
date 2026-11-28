"""AI settings, the client and GET /api/ai/status (against the fake server)."""

import asyncio
import logging
from typing import Any

import pytest
from fastapi.testclient import TestClient
from openai.types.chat import ChatCompletionChunk
from pydantic import ValidationError

from beacon.ai import client as ai_client
from beacon.config import Settings
from beacon.main import create_app
from tests.conftest import PASSWORD
from tests.fakes.openai_server import FakeOpenAI, Reply, ToolCall

KEY = "sk-test-secret-key"


def test_unconfigured_answers_200_configured_false(user_client: TestClient) -> None:
    response = user_client.get("/api/ai/status")
    assert response.status_code == 200
    assert response.json()["configured"] is False
    assert response.json()["reachable"] is None


def test_status_needs_login(client: TestClient) -> None:
    assert client.get("/api/ai/status").status_code == 401


def test_reachable_lists_models(ai_client_app: TestClient, fake_ai: FakeOpenAI) -> None:
    body = ai_client_app.get("/api/ai/status").json()
    assert body["configured"] is True
    assert body["reachable"] is True
    assert body["default_model"] == "test-orchestrator"
    assert body["fast_model"] == "test-fast"
    assert body["embed_model"] == "test-embed"
    assert body["models"] == ["test-orchestrator", "test-strong"]
    assert KEY not in str(body)


def test_endpoint_down_is_unreachable(ai_settings: Settings, fake_ai: FakeOpenAI) -> None:
    fake_ai.down = True
    with TestClient(create_app(ai_settings)) as c:
        c.post("/api/auth/login", json={"password": PASSWORD})
        body = c.get("/api/ai/status").json()
    assert body["configured"] is True
    assert body["reachable"] is False
    assert "503" in body["detail"]


def test_status_is_cached(ai_client_app: TestClient, fake_ai: FakeOpenAI) -> None:
    ai_client_app.get("/api/ai/status")
    fake_ai.down = True
    # Still the cached answer: the panel polls, the proxy is not hammered.
    assert ai_client_app.get("/api/ai/status").json()["reachable"] is True


def test_the_key_never_shows(ai_settings: Settings, caplog: pytest.LogCaptureFixture) -> None:
    assert KEY not in repr(ai_settings)
    assert KEY not in str(ai_settings.model_dump())
    caplog.set_level(logging.DEBUG)
    with TestClient(create_app(ai_settings)) as c:
        c.post("/api/auth/login", json={"password": PASSWORD})
        c.get("/api/ai/status")
    assert KEY not in caplog.text


def test_a_url_without_a_model_is_refused_at_start() -> None:
    with pytest.raises(ValidationError, match="BEACON_AI_MODEL"):
        Settings(ai_base_url="http://llm.test/v1")


def test_a_blank_url_is_off() -> None:
    assert Settings(ai_base_url="  ").ai_enabled is False


def test_model_list_puts_the_default_first() -> None:
    settings = Settings(ai_base_url="http://x/v1", ai_model="a", ai_models="b, a ,c")
    assert settings.ai_model_list == ["a", "b", "c"]
    assert settings.ai_fast == "a"


def test_unconfigured_client_raises_unavailable() -> None:
    with pytest.raises(ai_client.AiUnavailable):
        ai_client.AiClient(Settings()).sdk()


# --- the client against the fake server ------------------------------------------


def _collect(client: ai_client.AiClient, **kwargs: Any) -> list[ChatCompletionChunk]:
    async def go() -> list[ChatCompletionChunk]:
        try:
            return [chunk async for chunk in client.stream_chat(**kwargs)]
        finally:
            await client.close()

    return asyncio.run(go())


def test_stream_chat_yields_text_and_tool_calls(ai_settings: Settings, fake_ai: FakeOpenAI) -> None:
    fake_ai.script.append(Reply(text="Hello there", tool_calls=[ToolCall("list_sessions", {})]))
    chunks = _collect(
        ai_client.AiClient(ai_settings),
        model="test-orchestrator",
        messages=[{"role": "user", "content": "hi"}],
    )
    text = "".join(c.choices[0].delta.content or "" for c in chunks if c.choices)
    assert text == "Hello there"
    names = [
        call.function.name
        for c in chunks
        if c.choices
        for call in c.choices[0].delta.tool_calls or []
        if call.function and call.function.name
    ]
    assert names == ["list_sessions"]
    assert fake_ai.models_called() == ["test-orchestrator"]


def test_a_503_is_offline_and_never_retried(ai_settings: Settings, fake_ai: FakeOpenAI) -> None:
    fake_ai.script.append(Reply(status=503))
    with pytest.raises(ai_client.AiFailed) as info:
        _collect(ai_client.AiClient(ai_settings), model="test-orchestrator", messages=[])
    assert info.value.offline is True
    assert len(fake_ai.chat_requests) == 1


def test_a_400_is_a_failure_not_offline(ai_settings: Settings, fake_ai: FakeOpenAI) -> None:
    fake_ai.script.append(Reply(status=400))
    with pytest.raises(ai_client.AiFailed) as info:
        _collect(ai_client.AiClient(ai_settings), model="test-orchestrator", messages=[])
    assert info.value.offline is False


def test_embed_normalises_and_prefixes_queries_only(
    ai_settings: Settings, fake_ai: FakeOpenAI
) -> None:
    settings = ai_settings.model_copy(update={"ai_embed_query_prefix": "Query: "})
    client = ai_client.AiClient(settings)

    async def go() -> tuple[list[list[float]], list[list[float]]]:
        try:
            return await client.embed(["doc"]), await client.embed(["q"], query=True)
        finally:
            await client.close()

    docs, queries = asyncio.run(go())
    assert len(docs[0]) == 1024
    assert abs(sum(v * v for v in docs[0]) - 1) < 1e-6
    assert fake_ai.embed_requests[0]["input"] == ["doc"]
    assert fake_ai.embed_requests[1]["input"] == ["Query: q"]
    assert len(queries[0]) == 1024


def test_embed_refuses_a_wrong_dimension(ai_settings: Settings, fake_ai: FakeOpenAI) -> None:
    fake_ai.dimensions = 768
    client = ai_client.AiClient(ai_settings)

    async def go() -> None:
        try:
            await client.embed(["doc"])
        finally:
            await client.close()

    with pytest.raises(ai_client.AiFailed, match="768 dimensions"):
        asyncio.run(go())
