"""Machines: enrollment from the panel, redemption from the machine, revocation."""

import re
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import audit, machines
from beacon.agents import dispatch, presence
from beacon.agents.presence import AgentStatus
from beacon.agents.protocol import CLOSE_REVOKED
from beacon.agents.wake import request_close
from beacon.api.deps import CurrentUser, Db, HumanPrincipal, SettingsDep
from beacon.auth.principals import Principal
from beacon.clock import utcnow
from beacon.config import Settings
from beacon.domain.audience import DEFAULT_AUDIENCE, Audience
from beacon.errors import Invalid
from beacon.ids import new_id
from beacon.models import AgentConnection, Enrollment, Machine

# Panel routes (cookie) and machine routes (token or nothing) are separate
# routers so the login requirement cannot be forgotten on one panel route.
panel = APIRouter(tags=["machines"], dependencies=[CurrentUser])
public = APIRouter(tags=["machines"])

# What a base URL may look like before it is pasted into a shell command.
# Deliberately strict: no quotes, spaces or `$`, so the generated command and
# install script cannot be turned into a different command.
SAFE_URL = re.compile(
    r"https?://(?:[A-Za-z0-9.\-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]+)?(?:/[A-Za-z0-9._~\-/]*)?"
)
# Machine names end up in event payloads, tokens (`|` is the HMAC separator)
# and the reporter's env file.
MACHINE_NAME = r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,99}$"


def base_url(request: Request, settings: Settings) -> str:
    url = (settings.public_url or str(request.base_url)).rstrip("/")
    if not SAFE_URL.fullmatch(url):
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            f"cannot build an install command for {url!r}; set BEACON_PUBLIC_URL",
        )
    return url


class EnrollmentCreate(BaseModel):
    # The ledger audience of the machine this invitation creates: `lan` only
    # for a machine that runs a model inside your network.
    audience: Audience = DEFAULT_AUDIENCE
    # Where the machine reaches Beacon, when that differs from BEACON_PUBLIC_URL
    # (an IP address, say, when the machine cannot resolve or trust the name).
    base_url: str | None = Field(default=None, max_length=300)


def _install_command(url: str, token: str, *, custom: bool) -> str:
    command = f"curl -fsSL {url}/install.sh | "
    if custom:
        # The script is generated for BEACON_PUBLIC_URL when that is set, which
        # may be an address this machine cannot reach (or trust): tell the
        # script where it was really fetched from.
        command += f"BEACON_INSTALL_URL='{url}' "
    return command + f"sh -s -- {token}"


class EnrollmentCreated(BaseModel):
    token: str
    expires_at: datetime
    command: str


class MachineSummary(BaseModel):
    machine_id: str
    name: str
    hostname: str | None
    enrolled_at: datetime
    last_seen_at: datetime | None
    revoked_at: datetime | None
    audience: Audience
    # The machine agent (PLAN-009): opt-in, presence, what it can do.
    agent: AgentStatus


def _summary(
    row: Machine, conn: AgentConnection | None, settings: Settings, now: datetime
) -> MachineSummary:
    return MachineSummary(
        machine_id=row.machine_id,
        name=row.name,
        hostname=row.hostname,
        enrolled_at=row.enrolled_at,
        last_seen_at=row.last_seen_at,
        revoked_at=row.revoked_at,
        audience=row.audience,
        agent=AgentStatus.build(row, conn, now, settings.agent_enabled),
    )


async def machine_summary(db: AsyncSession, row: Machine, settings: Settings) -> MachineSummary:
    conns = await presence.connections(db, [row.machine_id])
    return _summary(row, conns.get(row.machine_id), settings, utcnow())


@panel.post("/enrollments", response_model=EnrollmentCreated, status_code=201)
async def create_enrollment(
    request: Request,
    db: Db,
    settings: SettingsDep,
    actor: HumanPrincipal,
    body: EnrollmentCreate | None = None,
) -> EnrollmentCreated:
    """A single-use invitation for one machine, and the command that uses it.

    The token is an argument to `sh`, not part of the URL, so it does not end
    up in proxy access logs.
    """
    custom = body.base_url.strip().rstrip("/") if body and body.base_url else ""
    # An address the user typed is checked like any other before it is pasted
    # into a shell command; the default (BEACON_PUBLIC_URL or the request's) is
    # only built when it is needed.
    if custom and not SAFE_URL.fullmatch(custom):
        raise Invalid("not a usable address: use http(s)://host[:port][/path], no spaces or quotes")
    url = custom or base_url(request, settings)
    now = utcnow()
    token = machines.new_token(machines.ENROLLMENT_PREFIX)
    enrollment = Enrollment(
        enrollment_id=new_id(),
        token_hash=machines.hash_token(token),
        created_at=now,
        expires_at=now + machines.ENROLLMENT_TTL,
        audience=(body or EnrollmentCreate()).audience,
    )
    db.add(enrollment)
    audit.record(
        db,
        actor,
        "machine.enrollment_create",
        target=enrollment.enrollment_id,
        payload={"audience": enrollment.audience},
    )
    await db.commit()
    return EnrollmentCreated(
        token=token,
        expires_at=enrollment.expires_at,
        command=_install_command(url, token, custom=bool(custom)),
    )


@panel.get("/machines", response_model=list[MachineSummary])
async def list_machines(db: Db, settings: SettingsDep) -> list[MachineSummary]:
    """Live machines first, then revoked ones; newest enrollment first."""
    rows = list(
        await db.scalars(
            select(Machine).order_by(Machine.revoked_at.is_not(None), Machine.enrolled_at.desc())
        )
    )
    conns = await presence.connections(db, [row.machine_id for row in rows])
    now = utcnow()
    return [_summary(row, conns.get(row.machine_id), settings, now) for row in rows]


@panel.post("/machines/{machine_id}/revoke", response_model=MachineSummary)
async def revoke_machine(
    machine_id: str, db: Db, settings: SettingsDep, actor: HumanPrincipal
) -> MachineSummary:
    """Stop accepting this machine's token. Idempotent; the first revocation
    time is kept."""
    row = await db.get(Machine, machine_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown machine")
    if row.revoked_at is None:
        row.revoked_at = utcnow()
        audit.record(db, actor, "machine.revoke", target=machine_id, payload={"name": row.name})
        # Nothing queued for it is sent any more, and its agent socket, if
        # any, closes when this commits (4401).
        await dispatch.refuse_open_for_machine(db, machine_id, row.revoked_at)
        await request_close(db, machine_id, CLOSE_REVOKED)
        await db.commit()
    return await machine_summary(db, row, settings)


class MachinePatch(BaseModel):
    audience: Audience


@panel.patch("/machines/{machine_id}", response_model=MachineSummary)
async def update_machine(
    machine_id: str, body: MachinePatch, db: Db, settings: SettingsDep, actor: HumanPrincipal
) -> MachineSummary:
    """Change which ledger audience a machine's sessions read. Only the panel
    user can: a machine cannot widen its own."""
    row = await db.get(Machine, machine_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown machine")
    if row.audience != body.audience:
        row.audience = body.audience
        audit.record(
            db,
            actor,
            "machine.audience_set",
            target=machine_id,
            payload={"name": row.name, "audience": body.audience},
        )
        await db.commit()
    return await machine_summary(db, row, settings)


class EnrollRequest(BaseModel):
    token: str = Field(max_length=200)
    machine: str = Field(pattern=MACHINE_NAME)
    hostname: str | None = Field(default=None, max_length=255)
    # v1 reporters also send "tool"; ignored (extra fields are allowed).


class EnrollResponse(BaseModel):
    machine_id: str
    machine: str
    token: str


@public.post("/enroll", response_model=EnrollResponse)
async def enroll(body: EnrollRequest, db: Db) -> EnrollResponse:
    """Trade an enrollment token for this machine's own reporter token."""
    try:
        redeemed = await machines.redeem_enrollment(
            db, body.token, body.machine, body.hostname, utcnow()
        )
        if redeemed is None:
            # One message for unknown, used and expired: telling them apart
            # would only help someone guessing tokens.
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED, "invalid, already used or expired enrollment token"
            )
        machine, token, retired = redeemed
        # The new machine is the actor: it is the one that just proved itself.
        actor = Principal(
            kind="machine",
            id=machine.machine_id,
            machine_id=machine.machine_id,
            machine_name=machine.name,
        )
        for old_id in retired:
            audit.record(db, actor, "machine.revoke", target=old_id, payload={"name": machine.name})
            await dispatch.refuse_open_for_machine(db, old_id, machine.enrolled_at)
            await request_close(db, old_id, CLOSE_REVOKED)
        audit.record(
            db,
            actor,
            "machine.enroll",
            target=machine.machine_id,
            payload={"name": machine.name, "hostname": machine.hostname},
        )
        await db.commit()
    except IntegrityError:
        # Another enrollment took the same name at the same moment (partial
        # unique index uq_machines_live_name). Rolling back also un-uses the
        # enrollment token, so this one can simply be tried again.
        await db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, "another machine with this name is enrolling; try again"
        ) from None
    return EnrollResponse(machine_id=machine.machine_id, machine=machine.name, token=token)


class MachineIdentity(BaseModel):
    machine_id: str
    machine: str


@public.get("/machine", response_model=MachineIdentity)
async def whoami(db: Db, authorization: Annotated[str | None, Header()] = None) -> MachineIdentity:
    """Who a machine token belongs to. The installer calls this to prove the
    machine can report, without posting a fake event."""
    scheme, _, token = (authorization or "").partition(" ")
    machine = await machines.authenticate(db, token) if scheme.lower() == "bearer" else None
    if machine is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "unknown or revoked machine token")
    return MachineIdentity(machine_id=machine.machine_id, machine=machine.name)
