"""The KB link's worker jobs.

* ``kb.poll`` (every 60 s): the poller, scheduled only when ``BEACON_KB_URL``
  is set.
* ``kb.write`` (every 5 min): the Beacon-owned ``80-Agents/`` pages,
  scheduled only when ``BEACON_KB_WRITE_URL`` is set too.
* ``kb.create_adr`` (one-shot, queued by an acceptance): a new ADR page.

Each handler builds the KB adapter from the settings and hands it to a
function that takes it as an argument, which is what the tests call with a
fake KB. ``now`` can come from the payload
(``beacon-worker run-once kb.poll --now 2026-12-01``).
"""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from beacon.config import Settings, get_settings
from beacon.kb import adr, build_kb, panel_url, poller, render_log, writer
from beacon.ledger.jobs import payload_now
from beacon.worker.registry import handler, periodic


def kb_on(settings: Settings) -> bool:
    return settings.kb_enabled


@periodic("kb.poll", every=60, timeout=120, when=kb_on)
async def kb_poll(db: AsyncSession, payload: dict[str, Any]) -> None:
    kb = build_kb(get_settings())
    if kb is None:
        return
    await poller.poll(db, kb, now=payload_now(payload))


def kb_writes_on(settings: Settings) -> bool:
    return settings.kb_writes_enabled


@periodic("kb.write", every=300, timeout=240, when=kb_writes_on)
async def kb_write(db: AsyncSession, payload: dict[str, Any]) -> None:
    settings = get_settings()
    kb = build_kb(settings)
    if kb is None or not kb.writable:
        return
    # Unlike other handlers this one commits as it goes (once per page): an
    # external page write cannot be rolled back with the database.
    await writer.run(
        db, kb, now=payload_now(payload), zone=render_log.local_zone(), settings=settings
    )


@handler(adr.JOB, timeout=120)
async def kb_create_adr(db: AsyncSession, payload: dict[str, Any]) -> None:
    settings = get_settings()
    await adr.run_request(
        db,
        build_kb(settings),
        int(payload["request_id"]),
        now=payload_now(payload),
        panel_url=panel_url(settings),
    )
