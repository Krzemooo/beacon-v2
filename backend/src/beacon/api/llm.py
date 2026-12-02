"""GET /api/llm/*: the LLM calls a Phoenix server has traced (read only).

``/llm/status`` answers 200 even when the link is off, like ``/ai/status``.
The list carries metadata only; the prompt and answer text is served by the
detail of one call, clipped. All of that text is untrusted data: a model or a
user wrote it, and the panel must show it as text, never as markup. Every text
that leaves here has its secrets replaced first (``beacon.llm.masking``);
Phoenix keeps the original.
"""

from dataclasses import asdict
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Path, Query, Request
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from beacon.api.deps import CurrentUser
from beacon.errors import BadGateway, Conflict, NotFound, Unprocessable
from beacon.llm.masking import mask_calls, mask_detail
from beacon.llm.phoenix import InvalidCursor, PhoenixClient, PhoenixError
from beacon.llm.spans import SPAN_ID_PATTERN, CallStatus

router = APIRouter(prefix="/llm", tags=["llm"], dependencies=[CurrentUser])

MAX_CURSOR_CHARS = 2048
# What the panel is told when the tracing server fails; the cause goes to the log.
UPSTREAM_FAILED = "the tracing server did not answer"


class LlmStatus(BaseModel):
    configured: bool
    # None when not configured (nothing was asked).
    reachable: bool | None
    # Why it is not reachable, in Beacon's words; never the server's.
    detail: str | None
    project: str | None
    # Where a human opens Phoenix; None when BEACON_PHOENIX_BROWSE_URL is unset.
    browse_url: str | None


class LlmCall(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    span_id: str
    trace_id: str
    started_at: datetime
    duration_ms: int | None
    # What the client asked for (an alias such as "orchestrator") ...
    model: str | None
    # ... and the model id the provider actually served.
    upstream_model: str | None
    status: CallStatus
    finish_reason: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None
    # The requester as the proxy recorded it (an address).
    caller: str | None
    route: str | None
    # False when the server recorded no prompt/answer text.
    content_captured: bool
    # The call's trace page in Phoenix; None without BEACON_PHOENIX_BROWSE_URL.
    url: str | None


class LlmMessage(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    role: str
    # Tool calls appear as lines ``name(arguments)``.
    text: str
    # True when the text was cut at the limit.
    truncated: bool


class LlmCallDetail(LlmCall):
    input: list[LlmMessage]
    output: list[LlmMessage]


class LlmCallPage(BaseModel):
    calls: list[LlmCall]
    # Pass it back as ``cursor`` for the next (older) page; None at the end.
    next_cursor: str | None


def get_phoenix(request: Request) -> PhoenixClient:
    phoenix: PhoenixClient = request.app.state.phoenix
    return phoenix


def _configured(request: Request) -> PhoenixClient:
    phoenix = get_phoenix(request)
    if not phoenix.configured:
        raise Conflict("LLM call traces are not configured (BEACON_PHOENIX_URL is not set)")
    return phoenix


@router.get("/status", response_model=LlmStatus)
async def llm_status(request: Request) -> LlmStatus:
    phoenix = get_phoenix(request)
    if not phoenix.configured:
        return LlmStatus(
            configured=False, reachable=None, detail=None, project=None, browse_url=None
        )
    reach = await phoenix.reachability()
    return LlmStatus(
        configured=True,
        reachable=reach.reachable,
        detail=reach.detail,
        project=phoenix.settings.phoenix_project,
        browse_url=phoenix.settings.phoenix_browse_url,
    )


@router.get("/calls", response_model=LlmCallPage)
async def list_calls(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(min_length=1, max_length=MAX_CURSOR_CHARS)] = None,
) -> LlmCallPage:
    """One page of calls, newest first, metadata only."""
    phoenix = _configured(request)
    try:
        page = await phoenix.list_calls(limit=limit, cursor=cursor)
    except InvalidCursor as exc:
        raise Unprocessable(exc.reason) from None
    except PhoenixError:
        raise BadGateway(UPSTREAM_FAILED) from None
    # A hundred calls whose fields each end in "…" take a while to scan (the
    # scanner then looks for a cut secret): not on the event loop either.
    calls = await run_in_threadpool(mask_calls, page.calls)
    return LlmCallPage(
        calls=[LlmCall.model_validate(call) for call in calls],
        next_cursor=page.next_cursor,
    )


@router.get("/calls/{span_id}", response_model=LlmCallDetail)
async def get_call(
    request: Request,
    # The id goes into a request to the tracing server: only 16 hex digits pass.
    span_id: Annotated[str, Path(pattern=f"^{SPAN_ID_PATTERN}$")],
) -> LlmCallDetail:
    """One call with its prompt and answer, each message clipped and masked."""
    phoenix = _configured(request)
    try:
        detail = await phoenix.get_call(span_id)
    except PhoenixError:
        raise BadGateway(UPSTREAM_FAILED) from None
    if detail is None:
        raise NotFound("the tracing server has no such call")
    # A big call takes a while to scan: not on the event loop.
    detail = await run_in_threadpool(mask_detail, detail)
    return LlmCallDetail(
        **asdict(detail.call),
        input=[LlmMessage.model_validate(m) for m in detail.input],
        output=[LlmMessage.model_validate(m) for m in detail.output],
    )
