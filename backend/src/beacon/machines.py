"""Machine credentials: enrollment tokens and per-machine reporter tokens.

How a machine joins:

1. In the panel, "Add machine" creates an **enrollment token**: single use,
   valid for 30 minutes, worth exactly one machine.
2. On the machine, the install command trades it (``POST /enroll``) for a
   **machine token**, which the reporter keeps in ``~/.beacon/token`` and
   sends as ``Authorization: Bearer`` with every event.
3. The panel lists machines and can revoke one; its token stops working on
   the next event.

Only SHA-256 hashes of tokens are stored, so a copy of the database does not
hand out working credentials. A fast hash is enough here (unlike passwords,
which need scrypt): these tokens are 32 random bytes, so there is nothing to
guess and no dictionary to try.

The shared ``BEACON_INGEST_SECRET`` (HMAC tokens, ``ingest/hmac_tokens.py``)
keeps working alongside this, for machines wired to Beacon v1.
"""

import hashlib
import secrets
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.models import Enrollment, Machine

ENROLLMENT_TTL = timedelta(minutes=30)
# last_seen_at is written at most this often per machine, so a busy machine
# does not turn every event into an extra UPDATE.
LAST_SEEN_RESOLUTION = timedelta(seconds=60)

ENROLLMENT_PREFIX = "be_"
MACHINE_PREFIX = "bm_"


def new_token(prefix: str) -> str:
    # The prefix says what a leaked token is for; it also keeps machine tokens
    # from ever looking like an HMAC token ("v1.").
    return prefix + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_id() -> str:
    return secrets.token_hex(8)


async def redeem_enrollment(
    db: AsyncSession, token: str, name: str, hostname: str | None, now: datetime
) -> tuple[Machine, str, list[str]] | None:
    """Use up an enrollment token and create the machine it was for.

    Returns the new machine, its token (the only time the token exists in
    clear) and the ids of the live machines of the same name it retired, or
    None if the token is unknown, used or expired. The caller commits.
    """
    # One atomic UPDATE claims the token: two simultaneous redemptions of the
    # same token cannot both succeed, because only one of them finds the row
    # with `used_at IS NULL`.
    claimed = (
        await db.execute(
            update(Enrollment)
            .where(
                Enrollment.token_hash == hash_token(token),
                Enrollment.used_at.is_(None),
                Enrollment.expires_at > now,
            )
            .values(used_at=now)
            .returning(Enrollment.enrollment_id, Enrollment.audience)
        )
    ).one_or_none()
    if claimed is None:
        return None
    enrollment_id, audience = claimed

    # Re-installing a machine reuses its name: retire the old credential
    # rather than refusing, so "run the install command again" always works.
    retired = list(
        await db.scalars(
            update(Machine)
            .where(Machine.name == name, Machine.revoked_at.is_(None))
            .values(revoked_at=now)
            .returning(Machine.machine_id)
        )
    )
    token_clear = new_token(MACHINE_PREFIX)
    machine = Machine(
        machine_id=new_id(),
        name=name,
        hostname=hostname,
        token_hash=hash_token(token_clear),
        enrolled_at=now,
        # What the operator chose when creating the invitation.
        audience=audience,
    )
    db.add(machine)
    await db.flush()  # write the machine now so the enrollment can point at it
    await db.execute(
        update(Enrollment)
        .where(Enrollment.enrollment_id == enrollment_id)
        .values(machine_id=machine.machine_id)
    )
    return machine, token_clear, retired


async def authenticate(db: AsyncSession, token: str) -> Machine | None:
    """The live machine this token belongs to, or None."""
    return await db.scalar(
        select(Machine).where(Machine.token_hash == hash_token(token), Machine.revoked_at.is_(None))
    )


async def touch(db: AsyncSession, machine_id: str, now: datetime) -> None:
    """Record that the machine reported, at most once per LAST_SEEN_RESOLUTION."""
    await db.execute(
        update(Machine)
        .where(
            Machine.machine_id == machine_id,
            (Machine.last_seen_at.is_(None)) | (Machine.last_seen_at < now - LAST_SEEN_RESOLUTION),
        )
        .values(last_seen_at=now)
    )
