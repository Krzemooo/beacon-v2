"""The chat's ledger and KB read tools."""

import json

import httpx2
import pytest

from beacon.ai import loop
from beacon.ai.tools import read
from beacon.config import Settings
from beacon.kb import search
from tests.ai_helpers import INJECTION, run_tool
from tests.ledger_helpers import add, agent, make_project


def names(settings: Settings) -> set[str]:
    return {t["function"]["name"] for t in loop.tool_schemas(settings)}


@pytest.fixture
def ledger(settings: Settings) -> Settings:
    project_id = make_project(settings, "demo")
    writer = agent(settings, project_id)
    add(settings, writer, project_id, summary="the build uses uv and ruff")
    add(
        settings, writer, project_id, summary="LAN-only note about the build", visibility="lan-only"
    )
    add(settings, writer, project_id, summary=INJECTION[:200])
    return settings


def test_ledger_tools_are_always_offered_search_kb_only_when_configured(
    settings: Settings,
) -> None:
    assert {"ledger_digest", "ledger_search"} <= names(settings)
    assert "search_kb" not in names(settings)
    on = settings.model_copy(update={"kb_search_url": "http://kb-search.test"})
    assert "search_kb" in names(on)


def test_ledger_search_is_fenced_and_cloud_only_by_default(ledger: Settings) -> None:
    out = run_tool(ledger, "ledger_search", json.dumps({"query": "build", "project": "demo"}))
    assert out.ok and out.untrusted
    assert "<<<UNTRUSTED:ledger:" in out.content
    assert "the build uses uv and ruff" in out.content
    # lan-only entries stay out of what a cloud model reads.
    assert "LAN-only note" not in out.content
    lan = ledger.model_copy(update={"ai_ledger_audience": "lan"})
    out = run_tool(lan, "ledger_search", json.dumps({"query": "build", "project": "demo"}))
    assert "LAN-only note" in out.content


def test_ledger_digest(ledger: Settings) -> None:
    out = run_tool(ledger, "ledger_digest", json.dumps({"project": "demo"}))
    assert out.ok and out.untrusted
    assert "the build uses uv and ruff" in out.content
    assert "LAN-only note" not in out.content
    # The injected entry is inside the fence, its fake end marker broken up.
    assert INJECTION[:200] not in out.content
    assert len(out.content) <= read.fence.MAX_TOOL_CHARS


def test_ledger_tools_refuse_bad_input(ledger: Settings) -> None:
    out = run_tool(ledger, "ledger_digest", json.dumps({"project": "nope"}))
    assert not out.ok and "no project 'nope'" in out.content
    out = run_tool(ledger, "ledger_search", json.dumps({"query": "x", "project": "demo", "n": 3}))
    assert not out.ok and "invalid arguments" in out.content
    out = run_tool(
        ledger, "ledger_search", json.dumps({"query": "x", "project": "demo", "limit": 500})
    )
    assert not out.ok


def kb_service(request: httpx2.Request) -> httpx2.Response:
    n = int(request.url.params["n"])
    hits = [
        {"score": 0.9, "path": f"decisions/tls-{i}.md", "heading": "TLS", "text": "x" * 5000}
        for i in range(20)
    ]
    return httpx2.Response(200, json={"results": hits[:n]})


def test_search_kb(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search, "transport", httpx2.MockTransport(kb_service))
    on = settings.model_copy(update={"kb_search_url": "http://kb-search.test"})
    out = run_tool(on, "search_kb", json.dumps({"query": "what did we decide about TLS?", "n": 8}))
    assert out.ok and out.untrusted
    assert "<<<UNTRUSTED:kb:" in out.content
    assert out.content.count("decisions/tls-") == 8
    # Passages are capped by the client, so eight fit in the output cap.
    assert len(out.content) <= read.fence.MAX_TOOL_CHARS
    # At most eight.
    assert not run_tool(on, "search_kb", json.dumps({"query": "x", "n": 9})).ok


def test_search_kb_failure_is_a_refusal(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search, "transport", httpx2.MockTransport(lambda r: httpx2.Response(503)))
    on = settings.model_copy(update={"kb_search_url": "http://kb-search.test"})
    out = run_tool(on, "search_kb", json.dumps({"query": "tls"}))
    assert not out.ok
    assert "HTTP 503" in out.content
