"""The agent ledger's hook contributor (slot 20, capability ``context``).

* **SessionStart** (``BEACON_LEDGER_DIGEST_ENABLED``): the project's digest,
  within whatever the composer has left of the tool's budget. The reader's
  cursors (``session:<id>`` and ``participant:<machine>/<tool>``) advance
  to the rendered seq in the event's own transaction, so a digest that is
  not delivered (the event fails) is not marked as read either.
* **Stop** (``BEACON_LEDGER_NUDGE_ENABLED``, off by default): once per
  session, a one-line reminder to log what it found, when the session has
  done some work (``BEACON_LEDGER_NUDGE_MIN_EVENTS`` events) and written no
  entry. On ``Stop`` any context keeps the session going for one more turn,
  so this is rare by design; a Board directive on the same ``Stop`` is
  exclusive and wins (it runs first, in slot 10).

Fail closed: a session in no project gets nothing. Database work only (the
composer's rule): no network calls.
"""

from datetime import UTC, datetime

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert

from beacon.config import Settings
from beacon.hookout.compose import Capability, HookContext, HookContribution, register
from beacon.ledger import digest
from beacon.ledger.schema import Audience
from beacon.models import LedgerCursor, Project

NUDGE = (
    "[Beacon] Before stopping: log any finding or decision from this session with "
    "`beacon-log append` / the ledger_append tool (one line each), or reply 'nothing to log'."
)


def consumers(session_id: str, machine: str, tool: str) -> list[str]:
    """The reader's cursors, most specific first."""
    return [f"session:{session_id}", f"participant:{machine}/{tool}"]


def audience_of(tool: str, settings: Settings) -> Audience:
    return "lan" if tool in settings.ledger_lan_tool_set else "cloud"


class LedgerContributor:
    name = "ledger"
    slot = 20
    capability: Capability = "context"
    hooks = frozenset(["SessionStart", "Stop"])

    def enabled(self, settings: Settings) -> bool:
        return settings.ledger_digest_enabled or settings.ledger_nudge_enabled

    async def contribute(self, ctx: HookContext, budget: int) -> HookContribution | None:
        session = ctx.session
        if session.project_id is None:
            return None
        if ctx.hook == "SessionStart":
            return await self._digest(ctx, budget)
        if ctx.hook == "Stop":
            return await self._nudge(ctx, budget)
        return None

    async def _digest(self, ctx: HookContext, budget: int) -> HookContribution | None:
        if not ctx.settings.ledger_digest_enabled:
            return None
        session = ctx.session
        project = await ctx.db.get(Project, session.project_id)
        if project is None:
            return None
        readers = consumers(session.session_id, session.machine, session.tool)
        now = datetime.now(UTC)
        result = await digest.build_digest(
            ctx.db,
            project,
            audience=audience_of(session.tool, ctx.settings),
            budget=budget,
            consumer_ids=readers,
            session_id=session.session_id,
            git_head=session.git_head,
            now=now,
        )
        if not result.text:
            return None
        await digest.advance(ctx.db, project.project_id, readers, result.as_of_seq, now)
        return HookContribution(context=result.text)

    async def _nudge(self, ctx: HookContext, budget: int) -> HookContribution | None:
        settings = ctx.settings
        # stop_hook_active: this Stop follows one a hook already continued.
        if not settings.ledger_nudge_enabled or ctx.stop_hook_active or budget < len(NUDGE):
            return None
        session = ctx.session
        project_id = session.project_id
        consumer = f"session:{session.session_id}"
        nudged = await ctx.db.scalar(
            select(LedgerCursor.nudged_at).where(
                LedgerCursor.project_id == project_id, LedgerCursor.consumer_id == consumer
            )
        )
        if nudged is not None:
            return None
        params = {
            "sid": session.session_id,
            "pid": project_id,
            "min": settings.ledger_nudge_min_events,
        }
        # LIMIT inside: counting stops at the threshold.
        events = await ctx.db.scalar(
            text(
                "SELECT count(*) FROM (SELECT 1 FROM events WHERE session_id = :sid LIMIT :min) e"
            ),
            params,
        )
        if (events or 0) < settings.ledger_nudge_min_events:
            return None
        wrote = await ctx.db.scalar(
            text(
                "SELECT EXISTS (SELECT 1 FROM ledger WHERE project_id = :pid AND session_id = :sid)"
                " OR EXISTS (SELECT 1 FROM ephemeral WHERE project_id = :pid AND session_id = :sid)"
            ),
            params,
        )
        if wrote:
            return None
        now = datetime.now(UTC)
        stmt = insert(LedgerCursor).values(
            project_id=project_id, consumer_id=consumer, last_seq=0, nudged_at=now, updated_at=now
        )
        await ctx.db.execute(
            stmt.on_conflict_do_update(
                index_elements=[LedgerCursor.project_id, LedgerCursor.consumer_id],
                set_={"nudged_at": now, "updated_at": now},
            )
        )
        return HookContribution(context=NUDGE)


register(LedgerContributor())
