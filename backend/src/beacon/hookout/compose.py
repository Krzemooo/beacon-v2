"""The hook-response composer: the one place that decides what Beacon answers a hook.

When a reporter posts an event with the ``X-Beacon-Hook-Output`` header,
Beacon may answer with something for the running session: a task brief, a
digest, a permission decision. This is the only way into a running Claude
Code session, so it is built around a few rules, most of them learnt in v1:

* **Closed vocabulary, text not commands.** A contributor returns text to
  add to the session's context, or a permission grant for one named tool.
  Nothing here can run a command; the reporter checks the answer's shape
  again before printing it.
* **Deliver only to something that will act.** The header lists the
  reporter's capabilities (``context``, ``directives``, ``permissions``).
  A contributor whose capability is missing never runs, so nothing is
  claimed and then dropped on the machine.
* **Every package adds a contributor, none builds its own response.** One
  composer merges them in slot order within a per-tool character budget.
* **One answer per event.** The caller stores the rendered answer per
  ``event_id`` in the same transaction as the event, so a retried POST
  replays identical bytes and no contributor ever runs twice for one event.
* **A contributor cannot break ingest.** Each runs inside a SAVEPOINT with
  a Postgres ``statement_timeout``; on failure its own writes are rolled
  back, it is skipped, and the event is still stored.

Why a *database* timeout and not ``asyncio.timeout``: cancelling a task
while asyncpg is waiting for a query invalidates the whole connection, and
SQLAlchemy then refuses everything until a full rollback, which would lose
the event itself (found while testing this module). A ``statement_timeout`` makes Postgres
cancel the query and report an ordinary error, which rolls back to the
savepoint and leaves the connection usable. The consequence is a rule for
contributors: **database work only, no network calls** (anything slow is
precomputed by the worker).
"""

import logging
import time
from dataclasses import dataclass, field
from typing import Literal, Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.auth.principals import Principal
from beacon.config import Settings
from beacon.models import AgentSession

log = logging.getLogger(__name__)

Capability = Literal["context", "directives", "permissions"]
CAPABILITIES: frozenset[str] = frozenset(["context", "directives", "permissions"])

# The most a tool accepts as injected context. Claude Code moves anything
# over 10,000 characters to a file and shows only a preview; omp gets the same
# budget (the reporter refuses anything longer anyway).
BUDGETS = {"claude-code": 10_000, "omp": 10_000, "codex": 8_000}
DEFAULT_BUDGET = 6_000

# Per SQL statement a contributor runs (Postgres statement_timeout).
STATEMENT_TIMEOUT_MS = 500


def parse_capabilities(header: str | None) -> frozenset[str]:
    """``"context, directives"`` -> ``{"context", "directives"}``; unknown
    words are ignored, so a newer reporter does not break an older server."""
    if not header:
        return frozenset()
    words = {word.strip().lower() for word in header.split(",")}
    return frozenset(words & CAPABILITIES)


@dataclass(frozen=True)
class HookContext:
    """Everything a contributor may look at for one event."""

    db: AsyncSession
    settings: Settings
    principal: Principal
    session: AgentSession
    event_id: str
    tool: str
    hook: str
    caps: frozenset[str]
    tool_name: str | None = None
    stop_hook_active: bool = False


@dataclass(frozen=True)
class HookContribution:
    # Text for the session's context.
    context: str | None = None
    # PermissionRequest only: allow this exact tool.
    grant: str | None = None
    # True: no contributor after this one runs (a Board brief on Stop must
    # not be diluted by anything else).
    exclusive: bool = False


@dataclass(frozen=True)
class HookResult:
    """The composed answer, still tool-neutral. ``render`` turns it into the
    JSON one particular CLI understands."""

    hook: str
    context: str | None = None
    grant: str | None = None
    contributors: tuple[str, ...] = field(default=())


class Contributor(Protocol):
    """What a contributor looks like. A ``Protocol`` is checked by shape:
    any object with these attributes and this method qualifies, without
    inheriting from anything."""

    name: str
    # Lower runs first: 10 directives (Board), 20 ledger, 30 KB, 40 notice.
    slot: int
    capability: Capability
    hooks: frozenset[str]

    def enabled(self, settings: Settings) -> bool: ...

    async def contribute(self, ctx: HookContext, budget: int) -> HookContribution | None: ...


_registry: list[Contributor] = []


def register(contributor: Contributor) -> Contributor:
    """Add a contributor (called once, at import time, by its module)."""
    if any(c.name == contributor.name for c in _registry):
        raise ValueError(f"hook contributor {contributor.name!r} registered twice")
    _registry.append(contributor)
    _registry.sort(key=lambda c: c.slot)
    return contributor


def registered() -> tuple[Contributor, ...]:
    return tuple(_registry)


async def _set_statement_timeout(db: AsyncSession, value: str) -> None:
    # set_config(name, value, is_local=true) is SET LOCAL: it lasts until
    # the transaction ends, and is undone if we roll back to a savepoint
    # taken before it.
    await db.execute(text("SELECT set_config('statement_timeout', :value, true)"), {"value": value})


async def _run_one(
    contributor: Contributor, ctx: HookContext, budget: int
) -> HookContribution | None:
    """One contributor, in its own SAVEPOINT, with a per-statement timeout.

    ``begin_nested()`` issues ``SAVEPOINT``; if the block raises, SQLAlchemy
    rolls back to it, undoing only this contributor's writes (and the
    timeout setting). The event's own rows, written before, survive.
    """
    started = time.monotonic()
    try:
        previous = await ctx.db.scalar(text("SELECT current_setting('statement_timeout')"))
        async with ctx.db.begin_nested():
            await _set_statement_timeout(ctx.db, str(STATEMENT_TIMEOUT_MS))
            contribution = await contributor.contribute(ctx, budget)
            await _set_statement_timeout(ctx.db, str(previous))
    except Exception:
        # Logged, never raised: a broken contributor costs its own output,
        # not the event.
        log.exception("hook contributor %s failed; skipped", contributor.name)
        return None
    elapsed = time.monotonic() - started
    if elapsed > STATEMENT_TIMEOUT_MS / 1000:
        log.warning("hook contributor %s took %.2f s", contributor.name, elapsed)
    return contribution


async def compose(
    ctx: HookContext, contributors: tuple[Contributor, ...] | None = None
) -> HookResult | None:
    """Run every applicable contributor and merge what they return.

    ``contributors`` defaults to the registry; tests pass their own.
    """
    budget = BUDGETS.get(ctx.tool, DEFAULT_BUDGET)
    sections: list[str] = []
    used: list[str] = []
    grant: str | None = None

    for contributor in contributors if contributors is not None else registered():
        if (
            contributor.capability not in ctx.caps
            or ctx.hook not in contributor.hooks
            or not contributor.enabled(ctx.settings)
        ):
            continue
        # The sections are joined with "\n\n"; the separator takes budget too.
        remaining = budget - len("\n\n".join(sections)) - (2 if sections else 0)
        if ctx.hook != "PermissionRequest" and remaining <= 0:
            break
        contribution = await _run_one(contributor, ctx, remaining)
        if contribution is None:
            continue

        if ctx.hook == "PermissionRequest":
            # A permission answer is a decision, not context: the first
            # grant wins and text is ignored.
            if contribution.grant:
                grant = contribution.grant
                used.append(contributor.name)
                break
            continue

        if contribution.context:
            sections.append(contribution.context.strip())
            used.append(contributor.name)
            if contribution.exclusive:
                break

    if grant is not None:
        return HookResult(hook=ctx.hook, grant=grant, contributors=tuple(used))
    if not sections:
        return None
    # Hard truncation is the last defence; contributors are given the
    # remaining budget and should stay inside it.
    context = "\n\n".join(sections)[:budget]
    return HookResult(hook=ctx.hook, context=context, contributors=tuple(used))
