"""Principals: who is making a request.

Every write Beacon accepts is done *by* somebody, and the audit log records
who. This module turns the credentials Beacon knows (the login cookie, a
machine token, a v1 ingest token) into one small value, ``Principal``, that
the rest of the code passes around.

The rule that matters: **the server decides the principal**. A request body
never says who it is from; anything like ``"actor": "orchestrator"`` in a
payload is ignored, because the principal comes only from the credential.

Kinds (PLAN-004 §2.3):

* ``human``: the panel user, from the login cookie. There is one.
* ``machine``: an enrolled machine's ``bm_…`` token, or a v1 HMAC token
  (ingest only).
* ``session``: a machine token **plus** a session id the server has seen on
  that same machine. Derived, never a credential of its own.
* ``orchestrator``, ``policy``, ``system``: internal actors, never an HTTP
  credential.
* ``agent_conn``: the machine agent's WebSocket (a later package).
"""

import time
from dataclasses import dataclass
from typing import Literal

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import machines
from beacon.domain.audience import DEFAULT_AUDIENCE, Audience
from beacon.ingest import hmac_tokens
from beacon.models import AgentSession

# Literal: a str that type-checks only as one of these exact values. mypy
# rejects Principal(kind="admin", ...) before the code ever runs.
PrincipalKind = Literal[
    "human", "machine", "session", "orchestrator", "policy", "agent_conn", "system"
]


# frozen=True: instances cannot be changed after creation (assigning to a
# field raises). A principal is a fact about the request; nothing downstream
# should be able to "upgrade" it. Frozen dataclasses are also hashable.
@dataclass(frozen=True)
class Principal:
    kind: PrincipalKind
    # Stable identifier within the kind: "owner", a machine_id, a session_id...
    id: str
    machine_id: str | None = None
    machine_name: str | None = None
    session_id: str | None = None
    project_id: str | None = None
    # Which ledger entries this caller may read. Comes from the enrolled
    # machine's record, never from the request; everything without one
    # (the v1 shared secret, internal actors) reads the narrower audience.
    audience: Audience = DEFAULT_AUDIENCE


# The one panel user. ADR-039: password-only login, a single owner.
OWNER = Principal(kind="human", id="owner")
ORCHESTRATOR = Principal(kind="orchestrator", id="orchestrator")
SYSTEM = Principal(kind="system", id="system")


class SessionNotOnMachine(Exception):
    """The session id is unknown, or it was reported by a different machine."""


def bearer_token(authorization: str | None) -> str | None:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    return token


async def authenticate_ingest(
    db: AsyncSession,
    authorization: str | None,
    *,
    machine: str,
    session_id: str,
    ingest_secret: str,
) -> Principal:
    """The principal behind a ``POST /events``. Two credentials are accepted:

    * a **session-bound HMAC token** (``v1.…``) minted from the shared ingest
      secret: valid only for exactly this machine and session;
    * a **machine token** (``bm_…``) from enrollment: valid only for events
      that carry the name the machine was enrolled under.

    Raises ``HTTPException`` (401/403) on anything else.
    """
    token = bearer_token(authorization)
    if token is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "expected a Bearer token")

    if hmac_tokens.looks_like_ingest_token(token):
        try:
            claims = hmac_tokens.verify_token(token, ingest_secret, int(time.time()))
            hmac_tokens.check_binding(claims, machine=machine, session_id=session_id)
        except hmac_tokens.IngestTokenError as exc:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc
        # No enrolled machine row behind a v1 token, hence no machine_id.
        return Principal(kind="machine", id=f"hmac:{machine}", machine_name=machine)

    principal = await authenticate_machine(db, token)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "unknown or revoked machine token")
    if principal.machine_name != machine:
        # Said out loud because it is the classic silent failure: a machine
        # enrolled as "studio" whose hooks report as "studio.local".
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            f"this token belongs to machine {principal.machine_name!r}, the event says {machine!r}",
        )
    return principal


def machine_audience(stored: str) -> Audience:
    """The stored value as an ``Audience``; anything unexpected is the narrow one."""
    return "lan" if stored == "lan" else DEFAULT_AUDIENCE


async def authenticate_machine(db: AsyncSession, token: str) -> Principal | None:
    """A live enrolled machine's principal for a ``bm_…`` token, else None.

    v1 HMAC tokens are deliberately not accepted here: they are bound to one
    session for ingest and must not open any other door.
    """
    row = await machines.authenticate(db, token)
    if row is None:
        return None
    return Principal(
        kind="machine",
        id=row.machine_id,
        machine_id=row.machine_id,
        machine_name=row.name,
        audience=machine_audience(row.audience),
    )


async def session_principal(db: AsyncSession, machine: Principal, session_id: str) -> Principal:
    """Narrow a machine principal to one of its own sessions.

    A session id alone proves nothing (it shows up in logs and in the
    session's own context); it counts only together with the token of the
    machine that reported it.
    """
    if machine.kind != "machine" or machine.machine_id is None:
        raise SessionNotOnMachine("only an enrolled machine can act as a session")
    row = (
        await db.execute(
            select(AgentSession.machine, AgentSession.project_id).where(
                AgentSession.session_id == session_id
            )
        )
    ).one_or_none()
    if row is None or row.machine != machine.machine_name:
        raise SessionNotOnMachine("session not seen on this machine")
    return Principal(
        kind="session",
        id=session_id,
        machine_id=machine.machine_id,
        machine_name=machine.machine_name,
        session_id=session_id,
        project_id=row.project_id,
        audience=machine.audience,
    )
