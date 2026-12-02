"""An in-memory imitation of the Phoenix REST API Beacon reads, for tests.

Never a real Phoenix in CI. It reproduces what the client relies on:

* ``GET /v1/projects/{name}`` -> ``{data: {id, name, description}}``, 404 for a name
  the server does not have (what the client asks);
* ``GET /v1/projects`` -> ``{data: [{id, name}]}``, only the first ``LIST_PAGE`` projects
  like the real server's first page (the client never looks for its project there; it asks
  the list only to tell Phoenix's 404 from another server's);
* ``GET /v1/projects/{name}/spans`` -> ``{data, next_cursor}`` with ``limit``,
  an opaque ``cursor`` (here: an offset; ``bad`` is refused with 422 like a
  cursor the server never issued) and ``span_id``; an unknown project is 404;
* a key is checked as a Bearer token when the fake is given one (401 if not).

Reach it through ``fake.transport()``. Every request is kept in ``requests``;
``failure`` makes the next requests fail in one named way.
"""

import re
from dataclasses import dataclass, field
from typing import Any

import httpx2

PROJECT_NAME = "default"
PROJECT_ID = "UHJvamVjdDox"
# The real server pages the project list; the first page is this long.
LIST_PAGE = 100


def span_id(n: int) -> str:
    return f"{n:016x}"


def trace_id(n: int) -> str:
    return f"{n:032x}"


def llm_span(
    n: int,
    *,
    content: bool = True,
    status_code: str = "UNSET",
    finish_reason: str | None = "stop",
    start_time: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A LiteLLM chat span, numbered so ids and times are predictable: the
    higher ``n``, the newer. Generic data only."""
    attributes: dict[str, Any] = {
        "gen_ai.operation.name": "chat",
        "gen_ai.request.model": "orchestrator",
        "litellm.provider.model": "openai/example-model-q4",
        "gen_ai.usage.input_tokens": 20 + n,
        "gen_ai.usage.output_tokens": 5,
        "gen_ai.usage.total_tokens": 25 + n,
        "metadata.requester_ip_address": "192.0.2.7",
        "litellm.request.route": "/v1/chat/completions",
    }
    if finish_reason is not None:
        attributes["llm.finish_reason"] = finish_reason
        attributes["gen_ai.response.finish_reasons"] = [finish_reason]
    if content:
        attributes |= {
            "llm.input_messages.0.message.role": "user",
            "llm.input_messages.0.message.content": f"secret question {n}",
            "llm.output_messages.0.message.role": "assistant",
            "llm.output_messages.0.message.content": f"secret answer {n}",
        }
    attributes |= extra or {}
    second = f"{n % 60:02d}"
    return {
        "id": f"U3Bhbjo{n}",
        "name": "chat orchestrator",
        "context": {"trace_id": trace_id(n), "span_id": span_id(n)},
        "span_kind": "LLM",
        "start_time": start_time or f"2026-01-01T10:00:{second}.500000+00:00",
        "end_time": f"2026-01-01T10:00:{second}.750000+00:00",
        "status_code": status_code,
        "attributes": attributes,
    }


@dataclass
class FakePhoenix:
    # Newest first, as Phoenix answers with sort=start_time&order=desc.
    spans: list[Any] = field(default_factory=list)
    projects: list[dict[str, str]] = field(
        default_factory=lambda: [{"id": PROJECT_ID, "name": PROJECT_NAME}]
    )
    # When set, a request without exactly this Bearer key is a 401.
    key: str | None = None
    # None, "timeout", "refused", "garbage", "shape", "oversize" or "status:<code>".
    failure: str | None = None
    # A failure of the project route alone ("status:<code>"); the spans still answer.
    project_failure: str | None = None
    # A server that ignores ?span_id= and answers with its first span.
    ignores_span_filter: bool = False
    requests: list[httpx2.Request] = field(default_factory=list)

    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self._handle)

    def spans_requests(self) -> list[httpx2.Request]:
        return [r for r in self.requests if r.url.path.endswith("/spans")]

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        refused = self._refusal(request)
        if refused is not None:
            return refused
        if request.url.path == "/v1/projects":
            return httpx2.Response(
                200, json={"data": self.projects[:LIST_PAGE], "next_cursor": "next"}
            )
        by_name = re.fullmatch(r"/v1/projects/([^/]+)", request.url.path)
        if by_name is not None:
            return self._project(by_name.group(1))
        found = re.fullmatch(r"/v1/projects/([^/]+)/spans", request.url.path)
        if found is None:
            return httpx2.Response(404, json={"detail": "no such route"})
        if found.group(1) != PROJECT_NAME:
            return httpx2.Response(404, text=f"Project with name {found.group(1)} not found")
        return self._spans(request)

    def _project(self, name: str) -> httpx2.Response:
        if self.project_failure is not None:
            return httpx2.Response(
                int(self.project_failure.removeprefix("status:")), text="internal detail"
            )
        for project in self.projects:
            if project["name"] == name:
                return httpx2.Response(200, json={"data": {**project, "description": None}})
        return httpx2.Response(404, text=f"Project with name {name} not found")

    def _refusal(self, request: httpx2.Request) -> httpx2.Response | None:
        if self.key is not None and request.headers.get("authorization") != f"Bearer {self.key}":
            return httpx2.Response(401, text="Unauthorized: key rejected")
        if self.failure == "timeout":
            raise httpx2.ReadTimeout("too slow", request=request)
        if self.failure == "refused":
            raise httpx2.ConnectError("connection refused", request=request)
        if self.failure == "garbage":
            return httpx2.Response(200, content=b"<html>not json")
        if self.failure == "shape":
            return httpx2.Response(200, json=["not", "an", "object"])
        if self.failure == "oversize":
            return httpx2.Response(200, content=b" " * 5_000)
        if self.failure is not None and self.failure.startswith("status:"):
            return httpx2.Response(
                int(self.failure.removeprefix("status:")), text="internal detail of the server"
            )
        return None

    def _spans(self, request: httpx2.Request) -> httpx2.Response:
        query = request.url.params
        wanted = query.get("span_id")
        if wanted is not None and self.ignores_span_filter:
            return httpx2.Response(200, json={"data": self.spans[:1], "next_cursor": None})
        if wanted is not None:
            matches = [s for s in self.spans if s.get("context", {}).get("span_id") == wanted]
            return httpx2.Response(200, json={"data": matches, "next_cursor": None})
        cursor = query.get("cursor")
        if cursor == "bad":
            return httpx2.Response(422, text="Invalid cursor")
        start = int(cursor) if cursor else 0
        limit = int(query.get("limit", "100"))
        page = self.spans[start : start + limit]
        more = start + limit < len(self.spans)
        return httpx2.Response(
            200, json={"data": page, "next_cursor": str(start + limit) if more else None}
        )
