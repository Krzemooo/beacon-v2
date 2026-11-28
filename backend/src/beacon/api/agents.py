"""The machine agent in the panel: the per-machine opt-in and its actions."""

from fastapi import APIRouter
from pydantic import BaseModel

from beacon import audit
from beacon.agents.listener import request_close
from beacon.agents.protocol import CLOSE_DISABLED
from beacon.api.deps import CurrentUser, Db, HumanPrincipal, SettingsDep
from beacon.api.machines import MachineSummary, machine_summary
from beacon.errors import Conflict, NotFound
from beacon.models import Machine
from beacon.realtime.bus import notify

router = APIRouter(tags=["agents"], dependencies=[CurrentUser])


class AgentToggle(BaseModel):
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
            # Its agent socket, if any, closes when this commits (4403).
            await request_close(db, machine_id, CLOSE_DISABLED)
        await db.commit()
    return await machine_summary(db, row, settings)
