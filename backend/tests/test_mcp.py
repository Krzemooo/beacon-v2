"""The MCP facade at /mcp: JSON-RPC over HTTP, as an MCP client sends it.

Plain HTTP requests rather than the SDK's client, so the tests pin down the
wire format a real client depends on (exact path, status codes, headers).
"""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from beacon.config import Settings
from beacon.main import create_app
from beacon.mcp import server
from tests.conftest import PASSWORD, enroll_machine, post_event, unlink_session

# Streamable HTTP clients accept both; with json_response the server picks JSON.
ACCEPT = "application/json, text/event-stream"


def rpc(
    client: TestClient,
    token: str | None,
    method: str,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> Any:
    """POST one JSON-RPC request to /mcp and return the raw response."""
    all_headers = {"Accept": ACCEPT, **(headers or {})}
    if token is not None:
        all_headers["Authorization"] = f"Bearer {token}"
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return client.post("/mcp", json=body, headers=all_headers)


def call_tool(
    client: TestClient,
    token: str,
    name: str,
    arguments: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """``tools/call``; returns the JSON-RPC ``result``."""
    response = rpc(
        client, token, "tools/call", {"name": name, "arguments": arguments or {}}, headers
    )
    assert response.status_code == 200, response.text
    result: dict[str, Any] = response.json()["result"]
    return result


def whoami(client: TestClient, token: str, **kwargs: Any) -> dict[str, Any]:
    result = call_tool(client, token, "beacon_whoami", **kwargs)
    assert not result.get("isError"), result
    structured: dict[str, Any] = result["structuredContent"]
    # The same answer as text, for clients that ignore structured content.
    assert json.loads(result["content"][0]["text"]) == structured
    return structured


@pytest.fixture
def token(user_client: TestClient) -> str:
    """The bm_ token of a machine enrolled as "mac-mini"."""
    return enroll_machine(user_client)


def _mcp_audit(client: TestClient) -> list[tuple[str, str, str, str | None, str]]:
    rows = client.get("/api/audit").json()
    return [
        (r["action"], r["actor_kind"], r["actor_id"], r["target"], r["outcome"])
        for r in rows
        if r["action"].startswith("mcp.")
    ]


def test_initialize_and_list_tools(user_client: TestClient, token: str) -> None:
    response = rpc(
        user_client,
        token,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        },
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json")
    result = response.json()["result"]
    assert result["serverInfo"]["name"] == "beacon"
    assert "tools" in result["capabilities"]

    response = rpc(user_client, token, "tools/list")
    assert response.status_code == 200, response.text
    tools = {t["name"]: t for t in response.json()["result"]["tools"]}
    assert "beacon_whoami" in tools
    # The registry adds session_id to every tool; `call` never shows.
    properties = tools["beacon_whoami"]["inputSchema"]["properties"]
    assert set(properties) == {"session_id"}


def test_whoami_as_the_machine(user_client: TestClient, token: str) -> None:
    assert whoami(user_client, token) == {
        "kind": "machine",
        "machine": "mac-mini",
        "session_id": None,
        "project": None,
    }


def test_whoami_as_a_session_via_header_and_argument(user_client: TestClient, token: str) -> None:
    user_client.post("/api/projects", json={"slug": "demo", "name": "Demo"})
    remote = "https://github.com/example/demo.git"
    user_client.post("/api/projects/demo/repos", json={"remote_url": remote})
    post_event(user_client, machine="mac-mini", session_id="s-1", git_remote=remote)

    expected = {"kind": "session", "machine": "mac-mini", "session_id": "s-1", "project": "demo"}
    assert whoami(user_client, token, headers={"X-Beacon-Session": "s-1"}) == expected
    assert whoami(user_client, token, arguments={"session_id": "s-1"}) == expected


def test_a_session_without_a_project(
    user_client: TestClient, token: str, settings: Settings
) -> None:
    post_event(user_client, machine="mac-mini", session_id="s-1")
    unlink_session(settings, "s-1")
    assert whoami(user_client, token, arguments={"session_id": "s-1"})["project"] is None


def test_another_machines_session_is_refused(user_client: TestClient, token: str) -> None:
    post_event(user_client, machine="other-box", session_id="theirs")

    by_argument = call_tool(user_client, token, "beacon_whoami", {"session_id": "theirs"})
    by_header = call_tool(
        user_client, token, "beacon_whoami", headers={"X-Beacon-Session": "theirs"}
    )
    for result in (by_argument, by_header):
        assert result["isError"] is True
        # The SDK prefixes "Error executing tool beacon_whoami: ".
        assert result["content"][0]["text"].endswith("session not seen on this machine")

    unknown = call_tool(user_client, token, "beacon_whoami", {"session_id": "never-seen"})
    assert unknown["isError"] is True


def test_header_and_argument_must_agree(user_client: TestClient, token: str) -> None:
    post_event(user_client, machine="mac-mini", session_id="s-1")
    post_event(user_client, machine="mac-mini", session_id="s-2")
    result = call_tool(
        user_client,
        token,
        "beacon_whoami",
        {"session_id": "s-2"},
        headers={"X-Beacon-Session": "s-1"},
    )
    assert result["isError"] is True


def test_no_token_or_a_bad_one_is_401(user_client: TestClient, token: str) -> None:
    for bad in (None, "bm_not-a-real-token", "v1.not-for-mcp"):
        response = rpc(user_client, bad, "tools/list")
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"


def test_a_revoked_machine_is_401(user_client: TestClient, token: str) -> None:
    machine_id = user_client.get("/api/machines").json()[0]["machine_id"]
    user_client.post(f"/api/machines/{machine_id}/revoke")
    assert rpc(user_client, token, "tools/list").status_code == 401


def test_browser_requests_are_refused(user_client: TestClient, token: str) -> None:
    for origin in ("https://evil.example", "http://localhost:8000"):
        response = rpc(user_client, token, "tools/list", headers={"Origin": origin})
        assert response.status_code == 403


def test_the_path_is_exact(user_client: TestClient, token: str) -> None:
    """/mcp answers directly, never with a redirect to /mcp/."""
    response = rpc(user_client, token, "tools/list")
    assert response.status_code == 200
    assert not response.history


@pytest.fixture
def session_only_client(settings: Settings) -> Iterator[TestClient]:
    """An app with an extra tool that requires a session, logged in."""

    @server.tool("test_session_only", requires="session")
    async def test_session_only(call: server.ToolCall) -> str:
        """Only for sessions."""
        return f"hello {call.principal.session_id}"

    try:
        with TestClient(create_app(settings)) as client:
            client.post("/api/auth/login", json={"password": PASSWORD})
            yield client
    finally:
        # The registry is module-level: leave it as the other tests expect.
        del server.tools["test_session_only"]


def test_a_session_only_tool_refuses_the_bare_machine(session_only_client: TestClient) -> None:
    client = session_only_client
    token = enroll_machine(client)
    post_event(client, machine="mac-mini", session_id="s-1")

    refused = call_tool(client, token, "test_session_only")
    assert refused["isError"] is True
    assert "needs a session" in refused["content"][0]["text"]

    allowed = call_tool(client, token, "test_session_only", {"session_id": "s-1"})
    assert allowed["content"][0]["text"] == "hello s-1"
    assert [row[-1] for row in _mcp_audit(client)] == ["ok", "denied"]


def test_one_audit_row_per_call(user_client: TestClient, token: str) -> None:
    post_event(user_client, machine="mac-mini", session_id="s-1")
    post_event(user_client, machine="other-box", session_id="theirs")
    machine_id = user_client.get("/api/machines").json()[0]["machine_id"]

    whoami(user_client, token)
    whoami(user_client, token, arguments={"session_id": "s-1"})
    call_tool(user_client, token, "beacon_whoami", {"session_id": "theirs"})
    # Not tool calls: no audit row.
    rpc(user_client, token, "tools/list")
    rpc(user_client, None, "tools/list")

    # Newest first.
    assert _mcp_audit(user_client) == [
        ("mcp.beacon_whoami", "machine", machine_id, None, "denied"),
        ("mcp.beacon_whoami", "session", "s-1", "s-1", "ok"),
        ("mcp.beacon_whoami", "machine", machine_id, None, "ok"),
    ]


def test_disabled_mcp_is_a_real_404(settings: Settings, tmp_path: Path) -> None:
    """Even with the panel served, /mcp must not fall back to index.html."""
    (tmp_path / "index.html").write_text("<!doctype html><title>Beacon</title>")
    disabled = settings.model_copy(update={"mcp_enabled": False, "static_dir": tmp_path})
    with TestClient(create_app(disabled)) as client:
        for path in ("/mcp", "/mcp/", "/mcp/anything"):
            for response in (client.get(path), client.post(path, json={})):
                assert response.status_code == 404, path
                assert "<title>" not in response.text


def test_enabled_by_default() -> None:
    # The field's default, not Settings(): that would read the environment.
    assert Settings.model_fields["mcp_enabled"].default is True


def test_the_stateless_protocol_revision_works_too(user_client: TestClient, token: str) -> None:
    """Clients on the newest revision skip ``initialize`` and name the
    version in a header; the SDK routes those through a different code path,
    which must still see the authenticated caller."""
    post_event(user_client, machine="mac-mini", session_id="s-1")
    version = "2026-07-28"
    params = {
        "name": "beacon_whoami",
        "arguments": {"session_id": "s-1"},
        # This revision carries what initialize used to negotiate in _meta.
        "_meta": {
            "io.modelcontextprotocol/protocolVersion": version,
            "io.modelcontextprotocol/clientCapabilities": {},
        },
    }
    response = rpc(
        user_client,
        token,
        "tools/call",
        params,
        # The method and tool name are repeated in headers, for proxies.
        headers={
            "MCP-Protocol-Version": version,
            "Mcp-Method": "tools/call",
            "Mcp-Name": "beacon_whoami",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["result"]["structuredContent"]["kind"] == "session"
