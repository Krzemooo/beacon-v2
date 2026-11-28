"""The ledger's MCP tools answer exactly like the REST API, and only to a session."""

from typing import Any

from fastapi.testclient import TestClient

from tests.ledger_helpers import body, login, s_headers, world
from tests.test_mcp import call_tool, rpc

SESSION = {"X-Beacon-Session": "s-1"}


def _ok(result: dict[str, Any]) -> Any:
    assert not result.get("isError"), result
    return result["structuredContent"]


def _error(result: dict[str, Any]) -> str:
    assert result.get("isError") is True, result
    text: str = result["content"][0]["text"]
    return text


def test_the_schemas(client: TestClient) -> None:
    token = world(client)
    tools = {t["name"]: t for t in rpc(client, token, "tools/list").json()["result"]["tools"]}
    append = tools["ledger_append"]["inputSchema"]
    # No project, machine, trust or provenance argument: the server derives them.
    assert set(append["properties"]) == {
        "type",
        "summary",
        "subject",
        "body",
        "confidence",
        "visibility",
        "answers",
        "supersedes",
        "refs",
        "id",
        "session_id",
    }
    assert set(append["required"]) == {"type", "summary"}
    assert "checkpoint" not in str(append["properties"]["type"])
    assert set(tools["ledger_digest"]["inputSchema"]["properties"]) == {
        "budget_chars",
        "advance",
        "session_id",
    }
    assert set(tools["ledger_search"]["inputSchema"]["required"]) == {"query"}


def test_every_tool_needs_a_session(client: TestClient) -> None:
    token = world(client)
    for name, arguments in [
        ("ledger_append", {"type": "finding", "summary": "x"}),
        ("ledger_digest", {}),
        ("ledger_search", {"query": "x"}),
    ]:
        assert "needs a session" in _error(call_tool(client, token, name, arguments))
    # Another machine's session id is refused, not borrowed.
    unknown = call_tool(client, token, "ledger_digest", {"session_id": "nobody"})
    assert "session not seen on this machine" in _error(unknown)


def test_append_matches_rest_and_is_stamped_by_the_server(client: TestClient) -> None:
    token = world(client)
    stored = _ok(
        call_tool(
            client,
            token,
            "ledger_append",
            {
                "type": "decision",
                "subject": "db/pool",
                "summary": "Pool size 8",
                "body": "Benchmarked at 8 and 16.",
                "confidence": "high",
            },
            headers=SESSION,
        )
    )
    # The server picked the id, forced the proposal and stamped provenance.
    assert stored["seq"] == 1 and len(stored["id"]) == 26 and not stored["duplicate"]
    assert stored["status"] == "proposed"
    assert stored["body"] == [{"kind": "text", "text": "Benchmarked at 8 and 16."}]
    assert stored["provenance"]["trust"] == "agent"
    assert stored["provenance"]["session"] == "s-1"
    assert stored["source"].endswith("/sessions/s-1")

    rest = client.get(f"/api/projects/demo/ledger/entries/{stored['id']}", headers=s_headers(token))
    assert rest.status_code == 200, rest.text
    assert {k: v for k, v in stored.items() if k != "duplicate"} == rest.json()

    # A retry with the same id is stored once.
    again = _ok(
        call_tool(
            client,
            token,
            "ledger_append",
            {"type": "finding", "summary": "retry me", "id": "01JAAAAAAAAAAAAAAAAAAAAAAA"},
            headers=SESSION,
        )
    )
    same = _ok(
        call_tool(
            client,
            token,
            "ledger_append",
            {"type": "finding", "summary": "retry me", "id": "01JAAAAAAAAAAAAAAAAAAAAAAA"},
            headers=SESSION,
        )
    )
    assert (again["duplicate"], same["duplicate"], same["seq"]) == (False, True, again["seq"])


def test_append_refusals_are_tool_errors(client: TestClient) -> None:
    token = world(client)
    secret = "token ghp_" + "a1" * 20
    assert "github-token" in _error(
        call_tool(
            client, token, "ledger_append", {"type": "finding", "summary": secret}, headers=SESSION
        )
    )
    assert "subject" in _error(
        call_tool(
            client, token, "ledger_append", {"type": "decision", "summary": "x"}, headers=SESSION
        )
    )
    # Nothing was stored, and the refusals are audited as denied.
    login(client)
    assert client.get("/api/projects/demo/ledger/entries").json() == []
    audit = client.get("/api/audit").json()
    assert ("mcp.ledger_append", "denied") in {(r["action"], r["outcome"]) for r in audit}


def test_digest_and_search_match_rest(client: TestClient) -> None:
    token = world(client)
    client.post(
        "/api/ledger/entries",
        json=body(summary="The cache key ignores the locale"),
        headers=s_headers(token),
    )
    rest = client.get("/api/ledger/digest", headers=s_headers(token))
    first = _ok(call_tool(client, token, "ledger_digest", {}, headers=SESSION))
    assert first["digest"] == rest.text
    assert first["as_of_seq"] == int(rest.headers["X-Beacon-Ledger-Seq"]) == 1
    assert "The cache key ignores the locale" in first["digest"]
    # advance defaults to true over MCP: the entry is no longer new.
    second = _ok(call_tool(client, token, "ledger_digest", {}, headers=SESSION))
    assert "nothing new since your last read" in second["digest"]

    found = _ok(call_tool(client, token, "ledger_search", {"query": "locale"}, headers=SESSION))
    rest_found = client.get("/api/ledger/search?q=locale", headers=s_headers(token)).json()
    assert found["result"] == rest_found
    assert [e["summary"] for e in found["result"]] == ["The cache key ignores the locale"]
