"""Which sessions were started by Beacon (through a machine agent).

No column on ``sessions``: the agent chose the session id (``--session-id``)
and reported it in its ``start_session`` result, so "started by Beacon" is
a join. Ingest stays as it was. The join also requires the session to be
reported by the **same** machine the action went to: sessions are owned by
their first machine, and a hook from another machine with that id is not
linked.
"""

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.domain.agents import AgentActionKind
from beacon.models import AgentAction, AgentSession, Machine


async def started_by_beacon(db: AsyncSession, session_ids: list[str]) -> set[str]:
    if not session_ids:
        return set()
    rows = await db.scalars(
        select(AgentAction.session_id)
        .join(Machine, Machine.machine_id == AgentAction.machine_id)
        .join(
            AgentSession,
            and_(
                AgentSession.session_id == AgentAction.session_id,
                AgentSession.machine == Machine.name,
            ),
        )
        .where(
            AgentAction.kind == AgentActionKind.START_SESSION.value,
            AgentAction.session_id.in_(session_ids),
        )
    )
    return {session_id for session_id in rows if session_id is not None}
