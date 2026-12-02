"""Beacon's one connection to a Phoenix server (read only).

What the REST API does (checked against a live server):

* ``GET /v1/projects/{name}`` -> ``{data: {id, name, description}}`` (the
  name or the id will do); an unknown project is ``404``. The project list
  (``GET /v1/projects``) is paged: Beacon asks for the configured project by
  name, and reads one entry of the list only to tell such a 404 from a server
  that is not Phoenix;
* ``GET /v1/projects/{name}/spans?limit=&cursor=&sort=&order=&attribute=``
  -> ``{data: [span, ...], next_cursor}``; ``?span_id=`` selects one span;
* a key, when the server has authentication, is sent as a Bearer token;
* an unknown project is ``404`` on the spans route too, a cursor it did not
  issue is ``422``;
* a project name with ``/`` in it cannot be reached through either route
  (Phoenix says so in its own API description, and answers with its web page
  instead of JSON), so the setting refuses one; ``?``, ``#``, ``%``, spaces
  and other letters work when the name is escaped once.

**Fail closed.** ``BEACON_PHOENIX_URL`` unset: ``configured`` is False and
nothing is ever sent anywhere.

**Failures never carry the server's words.** A request that does not work
raises ``PhoenixError`` whose ``reason`` is a sentence of ours (the cause in
words: timeout, refused key, HTTP status). The response body and the key are
never part of it, so it is safe to log and to show.
"""

import asyncio
import json
import logging
import time
from dataclasses import dataclass, replace
from urllib.parse import quote

import httpx2

from beacon.config import Settings
from beacon.llm import spans
from beacon.llm.spans import Call, CallDetail

log = logging.getLogger(__name__)

REQUEST_TIMEOUT_SECONDS = 10.0
STATUS_TIMEOUT_SECONDS = 2.0
STATUS_CACHE_SECONDS = 15.0
PROJECT_CACHE_SECONDS = 60.0
# A page of 100 calls with their prompts is a few MB; more is not Phoenix.
MAX_RESPONSE_BYTES = 32 * 1024 * 1024
MAX_CURSOR_CHARS = 2048
# Only the LLM calls (not the proxy's own spans) are listed.
CALLS_FILTER = "gen_ai.operation.name:chat"
# Phoenix creates a project with its first span, so until the proxy has
# exported one the configured project is a 404 on the project and spans routes.
# That means "no calls yet" (the status says why), not a failure.
HTTP_PROJECT_NOT_FOUND = 404


class PhoenixError(Exception):
    """A request to the tracing server failed; ``reason`` is safe to show."""

    def __init__(self, reason: str, *, status: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status = status


class InvalidCursor(PhoenixError):
    """The server did not issue the cursor it was given."""


@dataclass(frozen=True, slots=True)
class Reachability:
    reachable: bool
    detail: str | None


@dataclass(frozen=True, slots=True)
class CallPage:
    calls: list[Call]
    next_cursor: str | None


def _failure(exc: Exception) -> PhoenixError:
    """A transport exception as a sentence (the class, never its text: some
    carry the URL)."""
    if isinstance(exc, httpx2.TimeoutException | TimeoutError):
        return PhoenixError("the tracing server did not answer in time")
    if isinstance(exc, httpx2.ConnectError):
        return PhoenixError("cannot connect to the tracing server")
    return PhoenixError("the tracing server could not be reached")


def _refusal(status: int) -> PhoenixError:
    if status in (401, 403):
        return PhoenixError(
            f"the tracing server refused the API key (HTTP {status})", status=status
        )
    return PhoenixError(f"the tracing server answered HTTP {status}", status=status)


class PhoenixClient:
    """One per process (``app.state.phoenix``). Each request uses a short-lived
    HTTP client, as the KB adapters do: the panel polls rarely."""

    def __init__(
        self, settings: Settings, *, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        self.settings = settings
        # Tests pass a transport that reaches an in-process fake server.
        self.transport = transport
        self._status: tuple[float, Reachability] | None = None
        self._project_id: tuple[float, str | None] | None = None

    @property
    def configured(self) -> bool:
        return self.settings.phoenix_enabled

    # --- the HTTP side ----------------------------------------------------------

    async def _get(
        self,
        path: str,
        params: dict[str, str | int],
        *,
        timeout_seconds: float = REQUEST_TIMEOUT_SECONDS,
    ) -> object:
        """The parsed JSON of ``GET <phoenix_url><path>``, or PhoenixError."""
        base = self.settings.phoenix_url
        if base is None:
            raise PhoenixError("LLM tracing is not configured")
        headers = {"Accept": "application/json"}
        key = self.settings.phoenix_api_key
        if key is not None:
            headers["Authorization"] = f"Bearer {key.get_secret_value()}"
        try:
            # One deadline for the whole exchange: the client's own timeouts
            # apply per phase, so a server that drips bytes would outlast them.
            async with asyncio.timeout(timeout_seconds):
                async with (
                    httpx2.AsyncClient(
                        transport=self.transport, timeout=timeout_seconds, follow_redirects=False
                    ) as client,
                    client.stream(
                        "GET", f"{base}{path}", params=params, headers=headers
                    ) as response,
                ):
                    if not response.is_success:
                        raise _refusal(response.status_code)
                    body = await _read_capped(response)
        # InvalidURL is not an HTTPError: a configured address httpx cannot
        # parse ("http://[::1") would otherwise be a 500 with the URL in the log.
        except (httpx2.HTTPError, httpx2.InvalidURL, TimeoutError) as exc:
            raise _failure(exc) from None
        try:
            return json.loads(body)
        except ValueError:  # JSONDecodeError and bad UTF-8 are both ValueErrors
            raise PhoenixError("the tracing server's answer is not JSON") from None

    def _project_path(self) -> str:
        # The project name is configuration, but it still goes into a path. Its
        # dots are escaped too: the HTTP client resolves "." and ".." segments,
        # so a project named ".." would otherwise ask for "/v1/spans".
        name = quote(self.settings.phoenix_project, safe="").replace(".", "%2E")
        return f"/v1/projects/{name}"

    def _spans_path(self) -> str:
        return f"{self._project_path()}/spans"

    # --- status -----------------------------------------------------------------

    async def reachability(self) -> Reachability:
        """Whether the server answers ``GET /v1/projects/{project}`` within 2 s
        (a Phoenix without the project is an answer too). Cached 15 s, so a
        panel polling the status does not hammer the server."""
        now = time.monotonic()
        if self._status is not None and now - self._status[0] < STATUS_CACHE_SECONDS:
            return self._status[1]
        try:
            project_id = await self._lookup_project(STATUS_TIMEOUT_SECONDS)
        except PhoenixError as exc:
            result = Reachability(False, exc.reason)
        else:
            self._project_id = (now, project_id)
            result = Reachability(True, self._missing_project_note(project_id))
        self._status = (now, result)
        return result

    def _missing_project_note(self, project_id: str | None) -> str | None:
        if project_id is not None:
            return None
        return f"the project '{self.settings.phoenix_project}' does not exist on the server yet"

    async def _lookup_project(self, timeout_seconds: float) -> str | None:
        """The id Phoenix gives the configured project, asked by name; None
        when the server is a Phoenix without such a project."""
        deadline = time.monotonic() + timeout_seconds
        try:
            return _project_id(
                await self._get(self._project_path(), {}, timeout_seconds=timeout_seconds)
            )
        except PhoenixError as exc:
            if exc.status != HTTP_PROJECT_NOT_FOUND:
                raise
        # Any web server answers 404 for a path it does not know. Only one that
        # also answers Phoenix's project list is a Phoenix without the project;
        # anything else is a wrong address, not "no calls yet". One shared
        # deadline: the status still answers within ``timeout_seconds``.
        remaining = max(deadline - time.monotonic(), 0.0)
        _page(await self._get("/v1/projects", {"limit": 1}, timeout_seconds=remaining))
        return None

    async def _configured_project_id(self) -> str | None:
        """The id Phoenix gives the configured project (cached 60 s); None
        when the server has no such project or cannot say."""
        now = time.monotonic()
        if self._project_id is not None and now - self._project_id[0] < PROJECT_CACHE_SECONDS:
            return self._project_id[1]
        try:
            found = await self._lookup_project(REQUEST_TIMEOUT_SECONDS)
        except PhoenixError:
            # Only the deep links depend on it; the list itself does not.
            return None
        self._project_id = (now, found)
        return found

    # --- calls ------------------------------------------------------------------

    async def list_calls(self, *, limit: int, cursor: str | None) -> CallPage:
        """One page of LLM calls, newest first (the server sorts)."""
        params: dict[str, str | int] = {
            "limit": limit,
            "sort": "start_time",
            "order": "desc",
            "attribute": CALLS_FILTER,
        }
        if cursor is not None:
            params["cursor"] = cursor
        try:
            data, next_cursor = _page(await self._get(self._spans_path(), params))
        except PhoenixError as exc:
            if cursor is not None and exc.status == 422:
                raise InvalidCursor("the cursor is not valid", status=422) from None
            if exc.status == HTTP_PROJECT_NOT_FOUND:
                return CallPage([], None)
            _log_failure(exc)
            raise
        calls = [call for span in data if (call := spans.parse_call(span)) is not None]
        if len(calls) < len(data):
            log.warning("skipped %d unreadable spans", len(data) - len(calls))
        return CallPage(await self._with_urls(calls), next_cursor)

    async def get_call(self, span_id: str) -> CallDetail | None:
        """One call with its messages; None when the server has no such span.

        ``span_id`` must already be validated (16 hex digits): it is the only
        caller-supplied text that reaches the server.
        """
        try:
            data, _ = _page(await self._get(self._spans_path(), {"span_id": span_id, "limit": 1}))
        except PhoenixError as exc:
            if exc.status == HTTP_PROJECT_NOT_FOUND:
                return None
            _log_failure(exc)
            raise
        for span in data:
            detail = spans.parse_detail(span)
            # Trust the server's filter only as far as the answer says.
            if detail is not None and detail.call.span_id == span_id:
                (call,) = await self._with_urls([detail.call])
                return replace(detail, call=call)
        return None

    async def _with_urls(self, calls: list[Call]) -> list[Call]:
        """Calls with the Phoenix page of their trace, if links are possible."""
        browse = self.settings.phoenix_browse_url
        if browse is None or not calls:
            return calls
        project_id = await self._configured_project_id()
        if project_id is None:
            return calls
        # model_copy() in tests skips the settings validator: strip again.
        base = f"{browse.rstrip('/')}/projects/{quote(project_id, safe='')}/traces"
        return [replace(call, url=f"{base}/{call.trace_id}") for call in calls]


def _log_failure(exc: PhoenixError) -> None:
    log.warning("tracing server request failed: %s", exc.reason)


async def _read_capped(response: httpx2.Response) -> bytes:
    """The body, refusing one over ``MAX_RESPONSE_BYTES``."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > MAX_RESPONSE_BYTES:
            raise PhoenixError("the tracing server's answer is too large")
        chunks.append(chunk)
    return b"".join(chunks)


def _object(body: object) -> dict[str, object]:
    if not isinstance(body, dict):
        raise PhoenixError("the tracing server's answer is not a Phoenix API response")
    return body


def _project_id(body: object) -> str:
    """The project's id from ``GET /v1/projects/{name}``."""
    project = _object(body).get("data")
    project_id = project.get("id") if isinstance(project, dict) else None
    if isinstance(project_id, str):
        return project_id
    raise PhoenixError("the tracing server's answer is not a Phoenix API response")


def _page(body: object) -> tuple[list[object], str | None]:
    """``(spans, next_cursor)`` from a spans answer."""
    answer = _object(body)
    data = answer.get("data")
    if not isinstance(data, list):
        raise PhoenixError("the tracing server's answer is not a Phoenix API response")
    cursor = answer.get("next_cursor")
    if cursor is not None and not (isinstance(cursor, str) and 0 < len(cursor) <= MAX_CURSOR_CHARS):
        raise PhoenixError("the tracing server's answer is not a Phoenix API response")
    return data, cursor
