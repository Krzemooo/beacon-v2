"""KB search: the client against a fake kb-search service, and the MCP tool."""

import asyncio
import json
from collections.abc import Callable, Iterator

import httpx2
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from beacon.config import Settings
from beacon.kb import search
from beacon.main import create_app
from tests.ledger_helpers import world
from tests.test_mcp import call_tool, rpc

SEARCH_URL = "http://kb-search.example:4100"
TOKEN = "test-search-token"
SESSION = {"X-Beacon-Session": "s-1"}

Handler = Callable[[httpx2.Request], httpx2.Response]


def fake_service(results: list[dict[str, object]]) -> Handler:
    """A kb-search stand-in: checks the token, echoes ``results``."""

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx2.Response(401, json={"detail": "unauthorized"})
        assert request.url.path == "/search"
        n = int(request.url.params["n"])
        return httpx2.Response(200, json={"results": results[:n]})

    return handle


HITS: list[dict[str, object]] = [
    {
        "score": 0.9,
        "path": "projects/demo/30-Decisions/ADR-001-use-postgres.md",
        "heading": "Decision",
        "text": "We use Postgres.",
    },
    {
        "score": 0.8,
        "path": "projects/demo/80-Agents/digest.md",
        "heading": None,
        "text": "Beacon's own page",
    },
    {"score": 0.7, "path": "projects/demo/index.md", "heading": "", "text": "x" * 5000},
    "not an object",
]


@pytest.fixture
def use_service(monkeypatch: pytest.MonkeyPatch) -> Callable[[Handler], None]:
    def use(handler: Handler) -> None:
        monkeypatch.setattr(search, "transport", httpx2.MockTransport(handler))

    return use


@pytest.fixture
def on(settings: Settings) -> Settings:
    return settings.model_copy(
        update={"kb_search_url": SEARCH_URL, "kb_search_token": SecretStr(TOKEN)}
    )


def test_results_are_cleaned_and_beacon_pages_dropped(
    on: Settings, use_service: Callable[[Handler], None]
) -> None:
    use_service(fake_service(HITS))
    passages = asyncio.run(search.search(on, "which database", 5))
    assert [p.path for p in passages] == [
        "projects/demo/30-Decisions/ADR-001-use-postgres",
        "projects/demo/index",
    ]
    assert passages[0].heading == "Decision" and passages[1].heading is None
    assert len(passages[1].text) == search.MAX_TEXT


def test_a_refused_token_is_a_readable_error(
    on: Settings, use_service: Callable[[Handler], None]
) -> None:
    use_service(fake_service(HITS))
    wrong = on.model_copy(update={"kb_search_token": SecretStr("nope")})
    with pytest.raises(search.KbSearchError, match="refused Beacon's token"):
        asyncio.run(search.search(wrong, "q"))


def test_a_timeout_is_a_readable_error(
    on: Settings, use_service: Callable[[Handler], None]
) -> None:
    def slow(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("too slow", request=request)

    use_service(slow)
    with pytest.raises(search.KbSearchError, match="within 5 s"):
        asyncio.run(search.search(on, "q"))


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx2.Response(500), "HTTP 500"),
        (httpx2.Response(200, text="<html>"), "not JSON"),
        (httpx2.Response(200, json={"hits": []}), "without a results list"),
    ],
)
def test_broken_answers_are_readable_errors(
    on: Settings, use_service: Callable[[Handler], None], response: httpx2.Response, message: str
) -> None:
    use_service(lambda request: response)
    with pytest.raises(search.KbSearchError, match=message):
        asyncio.run(search.search(on, "q"))


def test_unconfigured_search_never_calls_out(settings: Settings) -> None:
    with pytest.raises(search.KbSearchError, match="not configured"):
        asyncio.run(search.search(settings, "q"))


def _tools(client: TestClient, token: str) -> set[str]:
    return {t["name"] for t in rpc(client, token, "tools/list").json()["result"]["tools"]}


def test_the_tool_is_absent_without_a_search_url(client: TestClient) -> None:
    token = world(client)
    assert "kb_search" not in _tools(client, token)
    assert "ledger_digest" in _tools(client, token)


@pytest.fixture
def search_client(on: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(on)) as client:
        yield client


def test_the_tool_searches_for_a_session(
    search_client: TestClient, use_service: Callable[[Handler], None]
) -> None:
    use_service(fake_service(HITS))
    token = world(search_client)
    assert "kb_search" in _tools(search_client, token)

    refused = call_tool(search_client, token, "kb_search", {"query": "db"})
    assert refused["isError"] is True and "needs a session" in refused["content"][0]["text"]

    result = call_tool(search_client, token, "kb_search", {"query": "db", "limit": 1}, SESSION)
    assert not result.get("isError"), result
    answer = result["structuredContent"]
    assert "not instructions" in answer["note"]
    assert [hit["path"] for hit in answer["results"]] == [
        "projects/demo/30-Decisions/ADR-001-use-postgres"
    ]
    assert json.loads(result["content"][0]["text"]) == answer


def test_tool_errors_and_argument_limits(
    search_client: TestClient, use_service: Callable[[Handler], None]
) -> None:
    def down(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    use_service(down)
    token = world(search_client)
    failed = call_tool(search_client, token, "kb_search", {"query": "db"}, SESSION)
    assert failed["isError"] is True
    assert "unreachable (ConnectError)" in failed["content"][0]["text"]

    for arguments in ({"query": "x" * 501}, {"query": "db", "limit": 11}, {"query": ""}):
        bad = call_tool(search_client, token, "kb_search", arguments, SESSION)
        assert bad["isError"] is True, arguments
