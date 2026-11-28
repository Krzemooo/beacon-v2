"""The KB link's worker jobs.

* ``kb.poll`` (every 60 s): the poller, scheduled only when ``BEACON_KB_URL``
  is set.

Each handler builds the KB adapter from the settings and hands it to a
function that takes it as an argument, which is what the tests call with a
fake KB. ``now`` can come from the payload
(``beacon-worker run-once kb.poll --now 2026-12-01``).
"""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from beacon.config import Settings, get_settings
from beacon.kb import build_kb, poller
from beacon.ledger.jobs import payload_now
from beacon.worker.registry import periodic


def kb_on(settings: Settings) -> bool:
    return settings.kb_enabled


@periodic("kb.poll", every=60, timeout=120, when=kb_on)
async def kb_poll(db: AsyncSession, payload: dict[str, Any]) -> None:
    kb = build_kb(get_settings())
    if kb is None:
        return
    await poller.poll(db, kb, now=payload_now(payload))
