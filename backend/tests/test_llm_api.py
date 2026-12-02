"""Phoenix settings, the client and GET /api/llm/* (against the fake server)."""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from beacon.config import Settings
from beacon.llm import phoenix as phoenix_module
from beacon.llm.phoenix import PhoenixClient
from beacon.llm.spans import MAX_MESSAGE_CHARS
from beacon.main import create_app
from tests.conftest import PASSWORD
from tests.fakes.fake_phoenix import PROJECT_ID, FakePhoenix, llm_span, span_id, trace_id

KEY = "phx-test-secret-key"
BROWSE = "http://traces.test"
GENERIC_FAILURE = {"detail": "the tracing server did not answer"}

OpenApp = Callable[..., AbstractContextManager[TestClient]]


@pytest.fixture
def phoenix_settings(settings: Settings) -> Settings:
    """``settings`` with the Phoenix link configured (a fake is wired in below)."""
    return settings.model_copy(
        update={
            "phoenix_url": "http://phoenix.test",
            "phoenix_api_key": SecretStr(KEY),
            "phoenix_browse_url": BROWSE,
        }
    )


@pytest.fixture
def fake() -> FakePhoenix:
    return FakePhoenix(spans=[llm_span(n) for n in (3, 2, 1)], key=KEY)


@pytest.fixture
def open_app(phoenix_settings: Settings, fake: FakePhoenix) -> OpenApp:
    """``with open_app(browse_url=None) as c:`` is a logged-in client of an app
    whose Phoenix link goes to ``fake``; keyword arguments change settings."""

    @contextmanager
    def opened(**changes: Any) -> Iterator[TestClient]:
        settings = phoenix_settings.model_copy(update=changes)
        app = create_app(settings)
        # The client is built in create_app; swap it for one wired to the fake.
        app.state.phoenix = PhoenixClient(settings, transport=fake.transport())
        with TestClient(app) as c:
            assert c.post("/api/auth/login", json={"password": PASSWORD}).status_code == 204
            yield c

    return opened


@pytest.fixture
def llm(open_app: OpenApp) -> Iterator[TestClient]:
    with open_app() as c:
        yield c


# --- off, and who may ask -----------------------------------------------------------


def test_off_status_is_200_and_asks_nobody(user_client: TestClient) -> None:
    response = user_client.get("/api/llm/status")

    assert response.status_code == 200
    assert response.json() == {
        "configured": False,
        "reachable": None,
        "detail": None,
        "project": None,
        "browse_url": None,
    }


@pytest.mark.parametrize("path", ["/api/llm/calls", f"/api/llm/calls/{span_id(1)}"])
def test_off_calls_are_a_409_that_names_the_setting(user_client: TestClient, path: str) -> None:
    response = user_client.get(path)

    assert response.status_code == 409
    assert "BEACON_PHOENIX_URL" in response.json()["detail"]


@pytest.mark.parametrize(
    "path", ["/api/llm/status", "/api/llm/calls", f"/api/llm/calls/{span_id(1)}"]
)
def test_the_routes_need_a_login(
    client: TestClient, fake: FakePhoenix, path: str, phoenix_settings: Settings
) -> None:
    assert client.get(path).status_code == 401

    # Also with the link configured: a refusal, and nothing asked of Phoenix.
    app = create_app(phoenix_settings)
    app.state.phoenix = PhoenixClient(phoenix_settings, transport=fake.transport())
    with TestClient(app) as anonymous:
        assert anonymous.get(path).status_code == 401
    assert fake.requests == []


# --- settings -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "variable"),
    [("phoenix_url", "BEACON_PHOENIX_URL"), ("phoenix_browse_url", "BEACON_PHOENIX_BROWSE_URL")],
)
@pytest.mark.parametrize("value", ["ftp://phoenix", "phoenix:6006", "file:///tmp/x", "//phoenix"])
def test_an_address_that_is_not_http_is_refused_at_start(
    field: str, variable: str, value: str
) -> None:
    with pytest.raises(ValidationError, match=variable):
        Settings(**{field: value})


def test_blank_addresses_are_off_and_a_trailing_slash_is_dropped() -> None:
    off = Settings(phoenix_url="  ", phoenix_browse_url="")
    on = Settings(phoenix_url="http://phoenix.test:6006/", phoenix_browse_url=" https://t.test/ ")

    assert (off.phoenix_enabled, off.phoenix_browse_url) == (False, None)
    assert on.phoenix_url == "http://phoenix.test:6006"
    assert on.phoenix_browse_url == "https://t.test"


def test_the_project_defaults_to_default() -> None:
    assert Settings().phoenix_project == "default"
    assert Settings(phoenix_project="   ").phoenix_project == "default"
    assert Settings(phoenix_project="litellm").phoenix_project == "litellm"


def test_a_blank_key_is_none_and_a_real_one_stays_out_of_reprs() -> None:
    assert Settings(phoenix_api_key=SecretStr("  ")).phoenix_api_key is None
    settings = Settings(phoenix_url="http://phoenix.test", phoenix_api_key=SecretStr(KEY))

    assert KEY not in repr(settings)
    assert KEY not in str(settings.model_dump())


# --- status ---------------------------------------------------------------------------


def test_status_of_a_reachable_server(llm: TestClient, fake: FakePhoenix) -> None:
    response = llm.get("/api/llm/status")

    assert response.json() == {
        "configured": True,
        "reachable": True,
        "detail": None,
        "project": "default",
        "browse_url": BROWSE,
    }
    assert KEY not in response.text


def test_status_is_cached(llm: TestClient, fake: FakePhoenix) -> None:
    llm.get("/api/llm/status")
    fake.failure = "status:500"

    # The cached answer: the panel polls, the server is not hammered.
    assert llm.get("/api/llm/status").json()["reachable"] is True
    assert len(fake.requests) == 1


@pytest.mark.parametrize(
    ("failure", "words"),
    [
        pytest.param("timeout", "did not answer in time", id="timeout"),
        pytest.param("status:500", "HTTP 500", id="server-error"),
        pytest.param("garbage", "not JSON", id="garbage"),
        pytest.param("shape", "not a Phoenix API response", id="wrong-shape"),
    ],
)
def test_status_says_why_the_server_is_not_reachable(
    llm: TestClient, fake: FakePhoenix, failure: str, words: str
) -> None:
    fake.failure = failure

    body = llm.get("/api/llm/status").json()

    assert body["configured"] is True
    assert body["reachable"] is False
    assert words in body["detail"]
    assert "internal detail" not in body["detail"]  # the server's own text


def test_status_says_when_the_key_is_refused(open_app: OpenApp, fake: FakePhoenix) -> None:
    with open_app(phoenix_api_key=SecretStr("another-key")) as c:
        response = c.get("/api/llm/status")

    assert response.json()["reachable"] is False
    assert "refused the API key (HTTP 401)" in response.json()["detail"]
    assert "another-key" not in response.text
    assert KEY not in response.text


def test_status_says_when_the_project_is_not_there_yet(open_app: OpenApp) -> None:
    with open_app(phoenix_project="nothing-yet") as c:
        body = c.get("/api/llm/status").json()

    assert body["reachable"] is True
    assert "'nothing-yet' does not exist" in body["detail"]


def test_a_project_that_does_not_exist_yet_has_no_calls_not_a_failure(open_app: OpenApp) -> None:
    # Phoenix creates the project with its first span and answers 404 until
    # then: the panel shows the status hint and an empty list, not an error.
    with open_app(phoenix_project="nothing-yet") as c:
        listed = c.get("/api/llm/calls")
        detail = c.get(f"/api/llm/calls/{span_id(1)}")

    assert listed.status_code == 200
    assert listed.json() == {"calls": [], "next_cursor": None}
    assert detail.status_code == 404


# --- the list -------------------------------------------------------------------------


def test_the_list_maps_the_spans_newest_first(llm: TestClient, fake: FakePhoenix) -> None:
    response = llm.get("/api/llm/calls")

    assert response.status_code == 200
    body = response.json()
    assert body["next_cursor"] is None
    assert [c["span_id"] for c in body["calls"]] == [span_id(3), span_id(2), span_id(1)]
    assert body["calls"][0] == {
        "span_id": span_id(3),
        "trace_id": trace_id(3),
        "started_at": "2026-01-01T10:00:03.500000Z",
        "duration_ms": 250,
        "model": "orchestrator",
        "upstream_model": "openai/example-model-q4",
        "status": "ok",
        "finish_reason": "stop",
        "prompt_tokens": 23,
        "completion_tokens": 5,
        "total_tokens": 28,
        "caller": "192.0.2.7",
        "route": "/v1/chat/completions",
        "content_captured": True,
        "url": f"{BROWSE}/projects/{PROJECT_ID}/traces/{trace_id(3)}",
    }


def test_the_list_asks_for_newest_first_chat_spans_of_the_project(
    llm: TestClient, fake: FakePhoenix
) -> None:
    llm.get("/api/llm/calls")

    (request,) = fake.spans_requests()
    assert request.url.path == "/v1/projects/default/spans"
    assert dict(request.url.params) == {
        "limit": "25",
        "sort": "start_time",
        "order": "desc",
        "attribute": "gen_ai.operation.name:chat",
    }


def test_the_list_never_carries_prompt_or_answer_text(llm: TestClient) -> None:
    response = llm.get("/api/llm/calls")

    assert "secret question" not in response.text
    assert "secret answer" not in response.text
    assert all("input" not in c and "output" not in c for c in response.json()["calls"])


def test_a_cursor_goes_to_the_server_and_the_next_one_comes_back(
    llm: TestClient, fake: FakePhoenix
) -> None:
    first = llm.get("/api/llm/calls", params={"limit": 2}).json()
    second = llm.get("/api/llm/calls", params={"limit": 2, "cursor": first["next_cursor"]}).json()

    assert [c["span_id"] for c in first["calls"]] == [span_id(3), span_id(2)]
    assert first["next_cursor"] == "2"
    assert [c["span_id"] for c in second["calls"]] == [span_id(1)]
    assert second["next_cursor"] is None
    assert fake.spans_requests()[1].url.params["cursor"] == "2"


def test_a_cursor_the_server_refuses_is_a_422(llm: TestClient) -> None:
    response = llm.get("/api/llm/calls", params={"cursor": "bad"})

    assert response.status_code == 422
    assert response.json() == {"detail": "the cursor is not valid"}


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 101},
        {"limit": -1},
        {"limit": "many"},
        {"cursor": ""},
        {"cursor": "x" * 2049},
    ],
    ids=["zero", "over", "negative", "text", "empty-cursor", "long-cursor"],
)
def test_the_limit_and_cursor_are_bounded(
    llm: TestClient, fake: FakePhoenix, params: dict[str, Any]
) -> None:
    assert llm.get("/api/llm/calls", params=params).status_code == 422
    assert fake.requests == []


def test_the_largest_page_is_allowed(llm: TestClient, fake: FakePhoenix) -> None:
    assert llm.get("/api/llm/calls", params={"limit": 100}).status_code == 200
    assert fake.spans_requests()[0].url.params["limit"] == "100"


def test_an_unreadable_span_is_skipped_not_a_500(llm: TestClient, fake: FakePhoenix) -> None:
    fake.spans = [llm_span(3), "junk", {"context": {}}, llm_span(2, content=False)]

    response = llm.get("/api/llm/calls")

    assert response.status_code == 200
    calls = response.json()["calls"]
    assert [c["span_id"] for c in calls] == [span_id(3), span_id(2)]
    assert calls[1]["content_captured"] is False


# --- links into Phoenix -----------------------------------------------------------------


def test_the_link_is_the_browse_address_the_project_id_and_the_trace(llm: TestClient) -> None:
    url = llm.get("/api/llm/calls").json()["calls"][0]["url"]

    assert url == f"{BROWSE}/projects/{PROJECT_ID}/traces/{trace_id(3)}"


def test_without_a_browse_address_there_is_no_link_and_no_project_lookup(
    open_app: OpenApp, fake: FakePhoenix
) -> None:
    with open_app(phoenix_browse_url=None) as c:
        calls = c.get("/api/llm/calls").json()["calls"]

    assert [call["url"] for call in calls] == [None, None, None]
    assert [r.url.path for r in fake.requests] == ["/v1/projects/default/spans"]


def test_a_browse_address_ending_in_a_slash_does_not_double_it(open_app: OpenApp) -> None:
    # model_copy skips the settings validator, so the client itself must cope.
    with open_app(phoenix_browse_url=f"{BROWSE}/") as c:
        url = c.get("/api/llm/calls").json()["calls"][0]["url"]

    assert url == f"{BROWSE}/projects/{PROJECT_ID}/traces/{trace_id(3)}"


def test_the_project_id_is_looked_up_once_for_many_requests(
    llm: TestClient, fake: FakePhoenix
) -> None:
    llm.get("/api/llm/calls")
    llm.get("/api/llm/calls")

    assert [r.url.path for r in fake.requests].count("/v1/projects") == 1


def test_a_project_the_server_does_not_list_gives_no_link(
    llm: TestClient, fake: FakePhoenix
) -> None:
    fake.projects = [{"id": "other", "name": "other"}]

    assert llm.get("/api/llm/calls").json()["calls"][0]["url"] is None


def test_a_project_id_is_escaped_in_the_link(llm: TestClient, fake: FakePhoenix) -> None:
    fake.projects = [{"id": "a/b?c#d", "name": "default"}]

    url = llm.get("/api/llm/calls").json()["calls"][0]["url"]

    assert url == f"{BROWSE}/projects/a%2Fb%3Fc%23d/traces/{trace_id(3)}"


# --- the detail -----------------------------------------------------------------------


def test_the_detail_has_the_call_and_its_messages(llm: TestClient) -> None:
    response = llm.get(f"/api/llm/calls/{span_id(2)}")

    assert response.status_code == 200
    body = response.json()
    assert body["span_id"] == span_id(2)
    assert body["total_tokens"] == 27
    assert body["content_captured"] is True
    assert body["url"] == f"{BROWSE}/projects/{PROJECT_ID}/traces/{trace_id(2)}"
    assert body["input"] == [{"role": "user", "text": "secret question 2", "truncated": False}]
    assert body["output"] == [{"role": "assistant", "text": "secret answer 2", "truncated": False}]


def test_a_long_message_is_clipped_and_says_so(llm: TestClient, fake: FakePhoenix) -> None:
    fake.spans = [
        llm_span(
            4,
            content=False,
            extra={
                "llm.input_messages.0.message.role": "user",
                "llm.input_messages.0.message.content": "x" * (MAX_MESSAGE_CHARS + 1),
                "llm.input_messages.1.message.role": "user",
                "llm.input_messages.1.message.content": "y" * MAX_MESSAGE_CHARS,
            },
        )
    ]

    first, second = llm.get(f"/api/llm/calls/{span_id(4)}").json()["input"]

    assert len(first["text"]) == MAX_MESSAGE_CHARS
    assert first["truncated"] is True
    assert len(second["text"]) == MAX_MESSAGE_CHARS
    assert second["truncated"] is False


def test_tool_calls_are_rendered_as_readable_lines(llm: TestClient, fake: FakePhoenix) -> None:
    prefix = "llm.output_messages.0.message."
    fake.spans = [
        llm_span(
            5,
            content=False,
            extra={
                prefix + "role": "assistant",
                prefix + "tool_calls.0.tool_call.function.name": "list_sessions",
                prefix + "tool_calls.0.tool_call.function.arguments": '{"limit": 3}',
            },
        )
    ]

    output = llm.get(f"/api/llm/calls/{span_id(5)}").json()["output"]

    assert output == [
        {"role": "assistant", "text": 'list_sessions({"limit": 3})', "truncated": False}
    ]


def test_a_call_without_recorded_content_says_so(llm: TestClient, fake: FakePhoenix) -> None:
    fake.spans = [llm_span(6, content=False)]

    body = llm.get(f"/api/llm/calls/{span_id(6)}").json()

    assert body["content_captured"] is False
    assert body["input"] == []
    assert body["output"] == []


def test_an_unknown_span_is_a_404(llm: TestClient) -> None:
    response = llm.get(f"/api/llm/calls/{span_id(99)}")

    assert response.status_code == 404


def test_a_span_the_server_returns_for_another_id_is_not_taken_for_this_one(
    llm: TestClient, fake: FakePhoenix
) -> None:
    # A server that ignored the span_id filter must not make us show a stranger.
    fake.spans = [llm_span(1)]
    fake.ignores_span_filter = True

    assert llm.get(f"/api/llm/calls/{span_id(99)}").status_code == 404


@pytest.mark.parametrize(
    "span",
    [
        "abc",
        "A03277C9F9CFBE67",
        "a03277c9f9cfbe6",
        "a03277c9f9cfbe677",
        "g03277c9f9cfbe67",
        "%2e%2e",
        "a03277c9f9cfbe67%0a",
        "a03277c9f9cfbe67%3Fx=1",
    ],
    ids=["short", "upper-case", "15", "17", "not-hex", "dots", "newline", "query"],
)
def test_a_span_id_that_is_not_16_hex_digits_never_reaches_the_server(
    llm: TestClient, fake: FakePhoenix, span: str
) -> None:
    assert llm.get(f"/api/llm/calls/{span}").status_code == 422
    assert fake.requests == []


@pytest.mark.parametrize("span", ["..%2Fv1%2Fprojects", "a/b", "../v1/projects"])
def test_a_span_id_with_slashes_matches_no_route_and_reaches_nothing(
    llm: TestClient, fake: FakePhoenix, span: str
) -> None:
    assert llm.get(f"/api/llm/calls/{span}").status_code == 404
    assert fake.requests == []


def test_a_valid_span_id_reaches_the_server_as_a_query_value_only(
    llm: TestClient, fake: FakePhoenix
) -> None:
    llm.get(f"/api/llm/calls/{span_id(2)}")

    (request,) = fake.spans_requests()
    assert request.url.path == "/v1/projects/default/spans"
    assert request.url.params["span_id"] == span_id(2)
    assert set(request.url.params.keys()) == {"span_id", "limit"}


def test_the_project_name_is_escaped_in_the_upstream_path(
    open_app: OpenApp, fake: FakePhoenix
) -> None:
    with open_app(phoenix_project="a/b c") as c:
        # The fake has no such project: no calls, the same as a real Phoenix.
        assert c.get("/api/llm/calls").json() == {"calls": [], "next_cursor": None}

    (request,) = fake.spans_requests()
    assert request.url.raw_path.startswith(b"/v1/projects/a%2Fb%20c/spans")


# --- the key --------------------------------------------------------------------------


def test_the_key_is_sent_as_a_bearer_header_and_nowhere_else(
    llm: TestClient, fake: FakePhoenix
) -> None:
    llm.get("/api/llm/status")
    llm.get("/api/llm/calls")
    llm.get(f"/api/llm/calls/{span_id(1)}")

    assert fake.requests
    for request in fake.requests:
        assert request.headers["authorization"] == f"Bearer {KEY}"
        assert KEY not in str(request.url)


def test_without_a_key_no_authorization_header_is_sent(
    open_app: OpenApp, fake: FakePhoenix
) -> None:
    fake.key = None
    with open_app(phoenix_api_key=None) as c:
        assert c.get("/api/llm/calls").status_code == 200

    assert all("authorization" not in r.headers for r in fake.requests)


# --- failures -------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/api/llm/calls", f"/api/llm/calls/{span_id(1)}"])
@pytest.mark.parametrize(
    "failure",
    [
        "status:401",
        "status:500",
        "status:403",
        "status:307",
        "timeout",
        "garbage",
        "shape",
        "oversize",
    ],
)
def test_a_server_that_fails_is_a_502_with_a_generic_detail(
    llm: TestClient,
    fake: FakePhoenix,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    failure: str,
) -> None:
    monkeypatch.setattr(phoenix_module, "MAX_RESPONSE_BYTES", 1_000)
    fake.failure = failure
    caplog.set_level(logging.DEBUG)

    response = llm.get(path)

    assert response.status_code == 502
    assert response.json() == GENERIC_FAILURE
    assert KEY not in response.text
    assert "internal detail" not in response.text
    # The cause is logged (without the key) for the operator.
    assert any(r.name == "beacon.llm.phoenix" for r in caplog.records)
    assert KEY not in caplog.text


def test_a_refused_key_is_a_502_and_never_echoed(
    open_app: OpenApp, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with open_app(phoenix_api_key=SecretStr("another-key")) as c:
        response = c.get("/api/llm/calls")

    assert response.status_code == 502
    assert response.json() == GENERIC_FAILURE
    assert "another-key" not in caplog.text
    assert "another-key" not in response.text


def test_an_address_httpx_cannot_parse_is_unreachable_not_a_500(open_app: OpenApp) -> None:
    # It starts with http://, so the settings accept it; the request cannot be built.
    with open_app(phoenix_url="http://[::1") as c:
        status = c.get("/api/llm/status").json()
        calls = c.get("/api/llm/calls")

    assert status["reachable"] is False
    assert status["detail"] == "the tracing server could not be reached"
    assert calls.status_code == 502
    assert calls.json() == GENERIC_FAILURE


def test_a_server_that_drips_its_answer_is_cut_off_by_the_overall_deadline(
    phoenix_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Every byte arrives quickly, so no per-read timeout would ever fire; only
    # the deadline for the whole exchange stops it. The answer does end (after
    # about 10 s, 50 times the deadline), so a missing deadline fails the test
    # instead of hanging it.
    monkeypatch.setattr(phoenix_module, "STATUS_TIMEOUT_SECONDS", 0.2)

    async def drip() -> AsyncIterator[bytes]:
        for _ in range(200):
            await asyncio.sleep(0.05)
            yield b" "

    app = create_app(phoenix_settings)
    app.state.phoenix = PhoenixClient(
        phoenix_settings,
        transport=httpx2.MockTransport(lambda request: httpx2.Response(200, content=drip())),
    )
    with TestClient(app) as c:
        assert c.post("/api/auth/login", json={"password": PASSWORD}).status_code == 204
        body = c.get("/api/llm/status").json()

    assert body["reachable"] is False
    assert body["detail"] == "the tracing server did not answer in time"
