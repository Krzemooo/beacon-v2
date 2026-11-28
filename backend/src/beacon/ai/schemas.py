"""The proposal card: what the panel and the turn's ``proposal`` event show.

Here, not in the API module, because the executor sends the same card on
the chat stream that the REST routes return.
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel

from beacon.models import Proposal


class ProposalOut(BaseModel):
    proposal_id: str
    conversation_id: str
    message_id: str | None
    tool_call_id: str | None
    action: str
    payload: dict[str, Any]
    # The policy in force when it was made (after the floor and the
    # read-untrusted rule).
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
