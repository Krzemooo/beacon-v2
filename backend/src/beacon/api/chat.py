"""The chat: conversations, their messages and proposals.

Human only, like every other panel route. ``DELETE`` archives (the
conversation is part of the audit trail of the proposals it made); the rows
themselves are only ever removed by deleting them in SQL, which cascades.
"""

from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import select

from beacon.ai import store
from beacon.ai.runner import ChatRunner, TurnHandle
from beacon.api.deps import CurrentUser, Db, SettingsDep
from beacon.api.stream import sse_frame
from beacon.config import Settings
from beacon.errors import Conflict, Unprocessable
from beacon.models import ChatMessage, Conversation, Proposal

router = APIRouter(prefix="/chat", tags=["chat"], dependencies=[CurrentUser])

MAX_TITLE = 200
MAX_MESSAGE = 8_000


class ConversationOut(BaseModel):
    conversation_id: str
    title: str
    # None: the default model (BEACON_AI_MODEL).
    model: str | None
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None

    @classmethod
    def build(cls, row: Conversation) -> "ConversationOut":
        return cls(
            conversation_id=row.conversation_id,
            title=row.title,
            model=row.model,
            created_at=row.created_at,
            updated_at=row.updated_at,
            archived_at=row.archived_at,
        )


class MessageOut(BaseModel):
    message_id: str
    seq: int
    role: str
    content: str | None
    tool_calls: list[dict[str, Any]] | None
    tool_call_id: str | None
    tool_name: str | None
    model: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    # The content carries fenced session text.
    untrusted: bool
    state: str
    created_at: datetime

    @classmethod
    def build(cls, row: ChatMessage) -> "MessageOut":
        return cls(
            message_id=row.message_id,
            seq=row.seq,
            role=row.role,
            content=row.content,
            tool_calls=row.tool_calls,
            tool_call_id=row.tool_call_id,
            tool_name=row.tool_name,
            model=row.model,
            prompt_tokens=row.prompt_tokens,
            completion_tokens=row.completion_tokens,
            untrusted=row.untrusted,
            state=row.state,
            created_at=row.created_at,
        )


class ProposalOut(BaseModel):
    proposal_id: str
    conversation_id: str
    message_id: str | None
    tool_call_id: str | None
    action: str
    payload: dict[str, Any]
    policy: str
    status: str
    # The turn that made it had read session text: it waits for a click
    # whatever the action's policy says.
    read_untrusted: bool
    decided_by_kind: str | None
    decided_at: datetime | None
    executed_at: datetime | None
    expires_at: datetime
    result: dict[str, Any] | None
    error: str | None
    created_at: datetime

    @classmethod
    def build(cls, row: Proposal) -> "ProposalOut":
        return cls(
            proposal_id=row.proposal_id,
            conversation_id=row.conversation_id,
            message_id=row.message_id,
            tool_call_id=row.tool_call_id,
            action=row.action,
            payload=row.payload,
            policy=row.policy,
            status=row.status,
            read_untrusted=row.read_untrusted,
            decided_by_kind=row.decided_by_kind,
            decided_at=row.decided_at,
            executed_at=row.executed_at,
            expires_at=row.expires_at,
            result=row.result,
            error=row.error,
            created_at=row.created_at,
        )


class ConversationDetail(ConversationOut):
    messages: list[MessageOut]
    proposals: list[ProposalOut]


class ConversationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Annotated[str, Field(max_length=MAX_TITLE)] | None = None
    model: Annotated[str, Field(max_length=200)] | None = None


def check_model(settings: Settings, model: str | None) -> None:
    """A conversation may only switch to a model the operator offered."""
    if model is not None and model not in settings.ai_model_list:
        offered = ", ".join(settings.ai_model_list) or "none: AI is not configured"
        raise Unprocessable(f"model {model!r} is not offered (BEACON_AI_MODELS: {offered})")


@router.get("/conversations", response_model=list[ConversationOut])
async def list_conversations(
    db: Db,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    before: Annotated[AwareDatetime | None, Query()] = None,
) -> list[ConversationOut]:
    """Newest activity first, archived ones left out. ``before`` (an
    ``updated_at``) pages further back."""
    query = select(Conversation).where(Conversation.archived_at.is_(None))
    if before is not None:
        query = query.where(Conversation.updated_at < before)
    rows = await db.scalars(query.order_by(Conversation.updated_at.desc()).limit(limit))
    return [ConversationOut.build(row) for row in rows]


@router.post("/conversations", response_model=ConversationOut, status_code=201)
async def create_conversation(
    body: ConversationIn, db: Db, settings: SettingsDep
) -> ConversationOut:
    check_model(settings, body.model)
    row = await store.create_conversation(db, body.title, body.model)
    await db.commit()
    return ConversationOut.build(row)


async def detail(db: Db, conversation_id: str) -> ConversationDetail:
    row = await store.get_conversation(db, conversation_id)
    messages = await store.messages(db, conversation_id)
    proposals = await store.proposals(db, conversation_id)
    return ConversationDetail(
        **ConversationOut.build(row).model_dump(),
        messages=[MessageOut.build(m) for m in messages],
        proposals=[ProposalOut.build(p) for p in proposals],
    )


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
async def get_conversation(conversation_id: str, db: Db) -> ConversationDetail:
    return await detail(db, conversation_id)


@router.patch("/conversations/{conversation_id}", response_model=ConversationOut)
async def update_conversation(
    conversation_id: str, body: ConversationIn, db: Db, settings: SettingsDep
) -> ConversationOut:
    """Rename, or switch the model. Only the fields present change;
    ``"model": null`` goes back to the default."""
    row = await store.get_conversation(db, conversation_id, for_update=True)
    fields = body.model_fields_set
    if "title" in fields:
        row.title = (body.title or "").strip() or store.DEFAULT_TITLE
    if "model" in fields:
        check_model(settings, body.model)
        row.model = body.model
    row.updated_at = store.utcnow()
    await store.announce(db, conversation_id)
    await db.commit()
    return ConversationOut.build(row)


class MessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: Annotated[str, Field(min_length=1, max_length=MAX_MESSAGE)]


def model_for(conversation: Conversation, settings: Settings) -> str:
    """The conversation's model if it is still offered, else the default."""
    if conversation.model in settings.ai_model_list:
        return conversation.model
    assert settings.ai_model is not None  # checked by the caller (ai_enabled)
    return settings.ai_model


async def _frames(handle: TurnHandle) -> AsyncIterator[str]:
    """The response body: the turn's events as SSE frames, until it ends.

    If the client goes away, Starlette cancels this generator; ``finally``
    then tells the turn to stop (it keeps running in its own task until it
    has saved what it has)."""
    finished = False
    try:
        while True:
            event = await handle.queue.get()
            if event is None:
                finished = True
                return
            yield sse_frame(event.kind, event.data)
    finally:
        if not finished:
            handle.cancel.set()


async def _single(event: str, data: dict[str, Any]) -> AsyncIterator[str]:
    yield sse_frame(event, data)


SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


@router.post(
    "/conversations/{conversation_id}/messages",
    response_class=StreamingResponse,
    responses={
        200: {"content": {"text/event-stream": {}}, "description": "The turn, as SSE."},
        409: {"description": "A turn is already running in this conversation."},
    },
)
async def post_message(
    conversation_id: str, body: MessageIn, request: Request, db: Db, settings: SettingsDep
) -> StreamingResponse:
    """Send a message; the answer streams back as Server-Sent Events:
    ``status``, ``delta``, ``tool_call``, ``tool_result``, ``proposal``,
    ``done``, ``error``. Read it with ``fetch`` (EventSource cannot POST)."""
    conversation = await store.get_conversation(db, conversation_id)
    if conversation.archived_at is not None:
        raise Conflict("this conversation is archived")
    if not settings.ai_enabled:
        detail = "AI is not configured (BEACON_AI_BASE_URL is not set)"
        return StreamingResponse(
            _single("status", {"state": "unconfigured", "detail": detail}),
            media_type="text/event-stream",
            headers=SSE_HEADERS,
        )
    model = model_for(conversation, settings)
    # End the read: the turn uses sessions of its own. (A rollback expires
    # the loaded rows, so everything needed from them is read before.)
    await db.rollback()
    runner: ChatRunner = request.app.state.chat
    handle = await runner.start(conversation_id, model, body.content)
    return StreamingResponse(_frames(handle), media_type="text/event-stream", headers=SSE_HEADERS)


@router.delete(
    "/conversations/{conversation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
async def archive_conversation(conversation_id: str, db: Db) -> None:
    row = await store.get_conversation(db, conversation_id, for_update=True)
    if row.archived_at is None:
        row.archived_at = store.utcnow()
        await store.announce(db, conversation_id)
    await db.commit()
