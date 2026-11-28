"""Settings -> Actions: which chat actions run by themselves (ADR-037).

Security configuration, so human only and audited (``policy.changed``).
"""

from datetime import datetime

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict

from beacon.ai import policy as policies
from beacon.ai.actions import DESCRIPTIONS
from beacon.api.deps import CurrentUser, Db, HumanPrincipal
from beacon.domain.actions import DEFAULT_POLICY, HARD_FLOOR, ActionName, Policy

router = APIRouter(prefix="/settings/action-policies", tags=["chat"], dependencies=[CurrentUser])


class ActionPolicyOut(BaseModel):
    action: ActionName
    description: str
    # What applies now (a hard-floor row forced to auto in SQL reads confirm).
    policy: Policy
    # No row stored: the default (confirm).
    is_default: bool
    # ADR-037's floor: never auto.
    hard_floor: bool
    allowed: list[Policy]
    updated_at: datetime | None
    updated_by: str | None


class PolicyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy: Policy


@router.get("", response_model=list[ActionPolicyOut])
async def list_policies(db: Db) -> list[ActionPolicyOut]:
    stored = await policies.stored_policies(db)
    out = []
    for action in ActionName:
        row = stored.get(action.value)
        raw = Policy(row.policy) if row is not None else DEFAULT_POLICY
        out.append(
            ActionPolicyOut(
                action=action,
                description=DESCRIPTIONS[action],
                policy=policies.floor(action, raw),
                is_default=row is None,
                hard_floor=action in HARD_FLOOR,
                allowed=policies.allowed(action),
                updated_at=row.updated_at if row is not None else None,
                updated_by=row.updated_by if row is not None else None,
            )
        )
    return out


@router.put("/{action}", response_model=ActionPolicyOut)
async def set_policy(
    action: ActionName, body: PolicyIn, db: Db, actor: HumanPrincipal
) -> ActionPolicyOut:
    """422 for ``auto`` on a hard-floor action (ADR-037)."""
    row = await policies.set_policy(db, actor, action, body.policy)
    await db.commit()
    return ActionPolicyOut(
        action=action,
        description=DESCRIPTIONS[action],
        policy=policies.floor(action, Policy(row.policy)),
        is_default=False,
        hard_floor=action in HARD_FLOOR,
        allowed=policies.allowed(action),
        updated_at=row.updated_at,
        updated_by=row.updated_by,
    )
