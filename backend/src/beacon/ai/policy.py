"""Per-action policies (ADR-037): auto, confirm or deny.

Only the human principal changes a policy, through the Settings page. The
hard floor (``start_session``, ``send_to_session``, ``answer_permission``
are never ``auto``) is enforced three times: the API refuses it (422),
``effective_policy`` reads such a row as ``confirm`` whatever the table
says, and a CHECK constraint keeps it out of the table in the first place.
"""

from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import audit
from beacon.auth.principals import Principal
from beacon.domain.actions import DEFAULT_POLICY, HARD_FLOOR, ActionName, Policy
from beacon.errors import Forbidden, Unprocessable
from beacon.models import ActionPolicy

ADR_037 = "ADR-037 (per-action execution policy)"


def allowed(action: ActionName) -> list[Policy]:
    if action in HARD_FLOOR:
        return [Policy.CONFIRM, Policy.DENY]
    return list(Policy)


def floor(action: ActionName, policy: Policy) -> Policy:
    """The policy that applies: ``auto`` on a hard-floor action is ``confirm``."""
    if action in HARD_FLOOR and policy is Policy.AUTO:
        return Policy.CONFIRM
    return policy


async def effective_policy(db: AsyncSession, action: ActionName) -> Policy:
    row = await db.get(ActionPolicy, action.value, populate_existing=True)
    stored = Policy(row.policy) if row is not None else DEFAULT_POLICY
    return floor(action, stored)


async def stored_policies(db: AsyncSession) -> dict[str, ActionPolicy]:
    rows: Sequence[ActionPolicy] = (await db.scalars(select(ActionPolicy))).all()
    return {row.action: row for row in rows}


async def set_policy(
    db: AsyncSession, actor: Principal, action: ActionName, policy: Policy
) -> ActionPolicy:
    """Change one action's policy (the caller commits)."""
    if actor.kind != "human":
        # Neither the orchestrator nor any session may widen what it can do.
        raise Forbidden("only the operator can change an action policy")
    if policy not in allowed(action):
        raise Unprocessable(
            f"{action.value} cannot be 'auto': it is on the hard floor of {ADR_037}; "
            "changing that needs a new decision record"
        )
    previous = await db.get(ActionPolicy, action.value)
    old = previous.policy if previous is not None else f"{DEFAULT_POLICY.value} (default)"
    now = datetime.now(UTC)
    # INSERT ... ON CONFLICT DO UPDATE: an "upsert", one statement whether or
    # not the row exists yet.
    statement = (
        insert(ActionPolicy)
        .values(action=action.value, policy=policy.value, updated_at=now, updated_by=actor.id)
        .on_conflict_do_update(
            index_elements=[ActionPolicy.action],
            set_={"policy": policy.value, "updated_at": now, "updated_by": actor.id},
        )
        .returning(ActionPolicy)
    )
    row = (await db.scalars(statement, execution_options={"populate_existing": True})).one()
    audit.record(
        db,
        actor,
        "policy.changed",
        target=action.value,
        payload={"action": action.value, "from": old, "to": policy.value},
    )
    return row
