"""Conversations and their messages in the database.

Every function takes the caller's session and never commits, like the
services elsewhere (the loop commits after each message, so a crash loses
at most the message being written).
"""

import secrets
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.config import Settings
from beacon.errors import NotFound
from beacon.models import ChatMessage, Conversation, Proposal
from beacon.realtime.bus import notify

DEFAULT_TITLE = "New conversation"


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return secrets.token_hex(8)


async def get_conversation(
    db: AsyncSession, conversation_id: str, *, for_update: bool = False
) -> Conversation:
    query = select(Conversation).where(Conversation.conversation_id == conversation_id)
    if for_update:
        query = query.with_for_update()
    found = await db.scalar(query.execution_options(populate_existing=True))
    if found is None:
        raise NotFound(f"no conversation {conversation_id!r}")
    return found


async def create_conversation(
    db: AsyncSession, title: str | None = None, model: str | None = None
) -> Conversation:
    now = utcnow()
    conversation = Conversation(
        conversation_id=new_id(),
        title=(title or "").strip() or DEFAULT_TITLE,
        model=model,
        created_at=now,
        updated_at=now,
    )
    db.add(conversation)
    await db.flush()
    await announce(db, conversation.conversation_id)
    return conversation


def model_for(conversation: Conversation, settings: Settings) -> str:
    """The conversation's model if it is still offered, else the default."""
    if conversation.model is not None and conversation.model in settings.ai_model_list:
        return conversation.model
    if settings.ai_model is None:
        raise ValueError("AI is not configured")
    return settings.ai_model


async def append_message(
    db: AsyncSession, conversation_id: str, role: str, content: str | None, **fields: Any
) -> ChatMessage:
    """Add a message with the next ``seq``.

    The conversation row is locked first (``FOR UPDATE``), so a running turn
    and an Approve click appending at the same moment queue behind each
    other instead of both taking the same number.
    """
    conversation = await get_conversation(db, conversation_id, for_update=True)
    last = await db.scalar(
        select(func.max(ChatMessage.seq)).where(ChatMessage.conversation_id == conversation_id)
    )
    now = utcnow()
    message = ChatMessage(
        message_id=new_id(),
        conversation_id=conversation_id,
        seq=(last or 0) + 1,
        role=role,
        content=content,
        created_at=now,
        **fields,
    )
    db.add(message)
    conversation.updated_at = now
    await db.flush()
    await announce(db, conversation_id, message.message_id)
    return message


async def messages(db: AsyncSession, conversation_id: str) -> Sequence[ChatMessage]:
    rows = await db.scalars(
        select(ChatMessage)
        .where(ChatMessage.conversation_id == conversation_id)
        .order_by(ChatMessage.seq)
    )
    return rows.all()


async def proposals(db: AsyncSession, conversation_id: str) -> Sequence[Proposal]:
    rows = await db.scalars(
        select(Proposal)
        .where(Proposal.conversation_id == conversation_id)
        .order_by(Proposal.created_at)
    )
    return rows.all()


async def announce(db: AsyncSession, conversation_id: str, message_id: str | None = None) -> None:
    """The global stream's ``chat`` kind: "this conversation changed", so a
    second tab re-reads it. Ids only; tokens never cross NOTIFY."""
    await notify(db, "chat", {"conversation_id": conversation_id, "message_id": message_id})
