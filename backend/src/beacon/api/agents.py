"""The machine agent in the panel: the per-machine opt-in and its actions."""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from beacon import audit
from beacon.agents import dispatch
from beacon.agents.protocol import CLOSE_DISABLED
from beacon.agents.wake import request_close
from beacon.api.deps import CurrentUser, Db, HumanPrincipal, SettingsDep
from beacon.api.machines import MachineSummary, machine_summary
from beacon.clock import utcnow
from beacon.errors import Conflict, NotFound
from beacon.models import AgentAction, Machine
from beacon.realtime.bus import notify

router = APIRouter(tags=["agents"], dependencies=[CurrentUser])


class AgentToggle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool


@router.patch("/machines/{machine_id}/agent", response_model=MachineSummary)
async def set_agent_enabled(
    machine_id: str, body: AgentToggle, db: Db, settings: SettingsDep, actor: HumanPrincipal
) -> MachineSummary:
    """Let (or stop letting) Beacon start and stop sessions on this machine.

    Human only, audited. Idempotent: setting the current value changes and
    records nothing."""
    row = await db.get(Machine, machine_id)
    if row is None:
        raise NotFound("unknown machine")
    if body.enabled and row.revoked_at is not None:
        raise Conflict("this machine is revoked; enroll it again first")
    if row.agent_enabled != body.enabled:
        row.agent_enabled = body.enabled
        verb = "enable" if body.enabled else "disable"
        audit.record(
            db, actor, f"machine.agent_{verb}", target=machine_id, payload={"name": row.name}
        )
        await notify(db, "agent", {"machine_id": machine_id, "change": f"agent_{verb}d"})
        if not body.enabled:
            # Nothing queued for it is sent any more, and its socket, if
            # any, closes when this commits (4403).
            await dispatch.refuse_open_for_machine(db, machine_id, utcnow())
            await request_close(db, machine_id, CLOSE_DISABLED)
        await db.commit()
    return await machine_summary(db, row, settings)


class AgentActionOut(BaseModel):
    """One row of the Machines page's action list. ``result`` can hold
    session output (the agent's report): show it as text, never as markup."""

    action_id: str
    kind: str
    state: str
    actor_kind: str
    actor_id: str
    session_id: str | None
    proposal_id: str | None
    params: dict[str, Any]
    created_at: datetime
    sent_at: datetime | None
    finished_at: datetime | None
    expires_at: datetime
    result: dict[str, Any] | None
    error_code: str | None
    error_message: str | None


@router.get("/machines/{machine_id}/agent/actions", response_model=list[AgentActionOut])
async def list_agent_actions(
    machine_id: str, db: Db, limit: Annotated[int, Query(ge=1, le=100)] = 20
) -> list[AgentActionOut]:
    """The machine's most recent agent actions, newest first."""
    if await db.get(Machine, machine_id) is None:
        raise NotFound("unknown machine")
    rows = await db.scalars(
        select(AgentAction)
        .where(AgentAction.machine_id == machine_id)
        .order_by(AgentAction.created_at.desc(), AgentAction.action_id.desc())
        .limit(limit)
    )
    return [AgentActionOut.model_validate(row, from_attributes=True) for row in rows]
