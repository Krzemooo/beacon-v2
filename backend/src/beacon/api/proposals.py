"""Approve or reject a proposal the chat model made (human only).

The buttons on a proposal card call these. Each is an atomic claim
(``UPDATE ... WHERE status = 'pending' RETURNING``): of two clicks, one
wins and the other gets 409, so nothing runs twice.
"""

from typing import Annotated

from fastapi import APIRouter, Query, Request
from sqlalchemy import select

from beacon.ai import executor, store
from beacon.ai.runner import ChatRunner
from beacon.ai.schemas import ProposalOut
from beacon.api.deps import CurrentUser, Db, HumanPrincipal, SettingsDep
from beacon.auth.principals import Principal
from beacon.config import Settings
from beacon.domain.actions import ProposalStatus
from beacon.models import Conversation, Proposal

router = APIRouter(prefix="/proposals", tags=["chat"], dependencies=[CurrentUser])


@router.get("", response_model=list[ProposalOut])
async def list_proposals(
    db: Db,
    status: Annotated[ProposalStatus | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[ProposalOut]:
    """Newest first; ``?status=pending`` for what waits for a click."""
    query = select(Proposal).order_by(Proposal.created_at.desc()).limit(limit)
    if status is not None:
        query = query.where(Proposal.status == status.value)
    return [ProposalOut.build(row) for row in await db.scalars(query)]


async def _decide(
    request: Request,
    proposal_id: str,
    approve: bool,
    actor: Principal,
    settings: Settings,
    db: Db,
) -> ProposalOut:
    row = await executor.decide(
        request.app.state.session_factory,
        proposal_id,
        approve=approve,
        actor=actor,
        settings=settings,
    )
    # Let the model react to the outcome, if AI is (still) on.
    if settings.ai_enabled:
        conversation = await db.get(Conversation, row.conversation_id)
        if conversation is not None and conversation.archived_at is None:
            runner: ChatRunner = request.app.state.chat
            runner.continue_later(row.conversation_id, store.model_for(conversation, settings))
    return ProposalOut.build(row)


@router.post("/{proposal_id}/approve", response_model=ProposalOut)
async def approve(
    proposal_id: str, request: Request, actor: HumanPrincipal, settings: SettingsDep, db: Db
) -> ProposalOut:
    """Run it now, as the operator. 409 unless it is pending."""
    return await _decide(request, proposal_id, True, actor, settings, db)


@router.post("/{proposal_id}/reject", response_model=ProposalOut)
async def reject(
    proposal_id: str, request: Request, actor: HumanPrincipal, settings: SettingsDep, db: Db
) -> ProposalOut:
    """Refuse it; the model is told. 409 unless it is pending."""
    return await _decide(request, proposal_id, False, actor, settings, db)
