"""GET /api/sessions/{id}/waiting-replies: does an operator's reply wait for this session?

Asked by the session's own reporter, not by the panel. An idle session
reports no hooks, so a reply waits for whatever the user types next. omp's
extension polls this while its session is idle; when a reply is waiting it
starts a turn, and that turn's ``UserPromptSubmit`` hook claims and carries
the reply the usual way (``board/hookout.py``). So the answer is ids only,
never text, and asking claims and records nothing.

The credential is the one ``POST /events`` takes (``authenticate_ingest``):
an enrolled machine's token for the machine named in ``machine``, or a v1
token bound to exactly this machine and session. The panel cookie is not
accepted: this router has no ``CurrentUser`` dependency, on purpose.
"""

from typing import Annotated

from fastapi import APIRouter, Header, Path, Query
from pydantic import BaseModel, ConfigDict, Field

from beacon.api.deps import Db, SettingsDep
from beacon.auth.principals import authenticate_ingest
from beacon.board import messages

router = APIRouter(prefix="/sessions", tags=["ingest"])

# The bounds POST /events puts on the same two values.
SessionId = Annotated[str, Path(min_length=1, max_length=200)]
MachineName = Annotated[
    str, Query(min_length=1, max_length=200, description="the machine the token is for")
]


class WaitingReplies(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Oldest first. Empty for a session that is unknown, another machine's,
    # or has nothing waiting, and while directives are off.
    message_ids: list[str] = Field(max_length=messages.WAITING_LIMIT)


@router.get("/{session_id}/waiting-replies", response_model=WaitingReplies)
async def waiting_replies(
    session_id: SessionId,
    machine: MachineName,
    db: Db,
    settings: SettingsDep,
    authorization: Annotated[str | None, Header()] = None,
) -> WaitingReplies:
    """Ids of the operator's replies still waiting for this session's next
    hook, oldest first, at most 10. Read only; machine credentials only."""
    secret = settings.ingest_secret.get_secret_value() if settings.ingest_secret else ""
    await authenticate_ingest(
        db, authorization, machine=machine, session_id=session_id, ingest_secret=secret
    )
    # authenticate_ingest has checked that the token is ``machine``'s, so
    # filtering by it shows the caller its own sessions only.
    ids = await messages.waiting(db, session_id, machine=machine, settings=settings)
    return WaitingReplies(message_ids=ids)
