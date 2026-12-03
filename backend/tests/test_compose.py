"""The hook-response composer (hookout/compose.py), with fake contributors
against a real database: the SAVEPOINT and timeout behaviour is exactly the
part a fake database would hide."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from beacon.auth.principals import Principal
from beacon.config import Settings
from beacon.db import create_engine, create_session_factory
from beacon.hookout.compose import (
    Capability,
    HookContext,
    HookContribution,
    HookResult,
    compose,
    parse_capabilities,
)
from beacon.models import AgentSession, Job
from tests.conftest import post_event

ALL_CAPS = frozenset(["context", "directives", "permissions"])


@dataclass
class Fake:
    """A contributor whose behaviour each test chooses."""

    name: str
    slot: int = 50
    capability: Capability = "context"
    hooks: frozenset[str] = frozenset(["SessionStart", "Stop", "PermissionRequest"])
    on: bool = True
    returns: HookContribution | None = None
    action: Callable[[HookContext], Awaitable[None]] | None = None
    budgets: list[int] = field(default_factory=list)

    def enabled(self, settings: Settings) -> bool:
        return self.on

    async def contribute(self, ctx: HookContext, budget: int) -> HookContribution | None:
        self.budgets.append(budget)
        if self.action is not None:
            await self.action(ctx)
        return self.returns


def _text(value: str, **kwargs: bool) -> HookContribution:
    return HookContribution(context=value, **kwargs)


def run(
    settings: Settings,
    contributors: list[Fake],
    *,
    hook: str = "SessionStart",
    tool: str = "claude-code",
    caps: frozenset[str] = ALL_CAPS,
) -> tuple[HookResult | None, int]:
    """Compose for the stored session-1, commit, and return the result plus
    the number of rows in `jobs` (what the fakes write to)."""

    async def go() -> tuple[HookResult | None, int]:
        engine = create_engine(settings.database_url)
        try:
            async with create_session_factory(engine)() as db:
                row = await db.get_one(AgentSession, "session-1")
                ctx = HookContext(
                    db=db,
                    settings=settings,
                    principal=Principal(kind="machine", id="m"),
                    session=row,
                    event_id="e-1",
                    tool=tool,
                    hook=hook,
                    caps=caps,
                )
                result = await compose(ctx, tuple(contributors))
                # The outer transaction must still be usable afterwards.
                await insert_job(ctx, "after-compose")
                await db.commit()
                count = await db.scalar(select(func.count()).select_from(Job))
                return result, count or 0
        finally:
            await engine.dispose()

    return asyncio.run(go())


async def insert_job(ctx: HookContext, kind: str) -> None:
    await ctx.db.execute(
        text("INSERT INTO jobs (kind, run_after, created_at) VALUES (:k, now(), now())"),
        {"k": kind},
    )


def test_capabilities_header() -> None:
    assert parse_capabilities(None) == frozenset()
    assert parse_capabilities(" Context , directives,bogus") == {"context", "directives"}


def test_contributors_run_in_slot_order_and_are_joined(
    client: TestClient, settings: Settings
) -> None:
    post_event(client)
    late = Fake("late", slot=40, returns=_text("second"))
    early = Fake("early", slot=10, returns=_text("first"))
    result, _ = run(settings, sorted([late, early], key=lambda c: c.slot))
    assert result is not None
    assert result.context == "first\n\nsecond"
    assert result.contributors == ("early", "late")


def test_capability_switch_and_hook_filters(client: TestClient, settings: Settings) -> None:
    post_event(client)
    no_cap = Fake("no-cap", capability="directives", returns=_text("x"))
    off = Fake("off", on=False, returns=_text("x"))
    wrong_hook = Fake("wrong-hook", hooks=frozenset(["Stop"]), returns=_text("x"))
    result, _ = run(settings, [no_cap, off, wrong_hook], caps=frozenset(["context"]))
    assert result is None
    assert no_cap.budgets == off.budgets == wrong_hook.budgets == []


def test_budget_is_per_tool_and_shrinks(client: TestClient, settings: Settings) -> None:
    post_event(client)
    big = Fake("big", slot=10, returns=_text("a" * 5000))
    second = Fake("second", slot=20, returns=_text("b" * 5000))
    result, _ = run(settings, [big, second], tool="codex")
    assert big.budgets == [8000]
    assert second.budgets == [8000 - 5000 - 2]  # minus the "\n\n" separator
    assert result is not None and len(result.context or "") == 8000  # hard-truncated


@pytest.mark.parametrize(
    ("tool", "budget"),
    [("claude-code", 10_000), ("omp", 10_000), ("codex", 8_000), ("some-other-agent", 6_000)],
)
def test_each_tool_has_its_own_budget(
    client: TestClient, settings: Settings, tool: str, budget: int
) -> None:
    post_event(client)
    long = Fake("long", returns=_text("a" * 20_000))
    result, _ = run(settings, [long], tool=tool)
    assert long.budgets == [budget]
    assert result is not None and len(result.context or "") == budget


def test_an_exclusive_contribution_stops_the_rest(client: TestClient, settings: Settings) -> None:
    post_event(client)
    brief = Fake("brief", slot=10, returns=_text("do the task", exclusive=True))
    later = Fake("later", slot=20, returns=_text("noise"))
    result, _ = run(settings, [brief, later], hook="Stop")
    assert result is not None and result.context == "do the task"
    assert later.budgets == []


def test_permission_request_takes_the_first_grant_only(
    client: TestClient, settings: Settings
) -> None:
    post_event(client)
    talk = Fake("talk", slot=5, returns=_text("context is ignored here"))
    grant = Fake("grant", slot=10, returns=HookContribution(grant="Bash"))
    other = Fake("other", slot=20, returns=HookContribution(grant="Edit"))
    result, _ = run(settings, [talk, grant, other], hook="PermissionRequest")
    assert result == HookResult(hook="PermissionRequest", grant="Bash", contributors=("grant",))
    assert other.budgets == []


def test_a_failing_contributor_loses_only_its_own_writes(
    client: TestClient, settings: Settings
) -> None:
    post_event(client)

    async def write_then_fail(ctx: HookContext) -> None:
        await insert_job(ctx, "from-broken")
        raise RuntimeError("boom")

    async def write(ctx: HookContext) -> None:
        await insert_job(ctx, "from-healthy")

    broken = Fake("broken", slot=10, action=write_then_fail, returns=_text("never"))
    healthy = Fake("healthy", slot=20, action=write, returns=_text("fine"))
    result, jobs = run(settings, [broken, healthy])
    assert result is not None and result.context == "fine"
    # from-healthy + after-compose; from-broken was rolled back to its savepoint.
    assert jobs == 2


def test_a_slow_query_is_cancelled_and_the_transaction_survives(
    client: TestClient, settings: Settings
) -> None:
    post_event(client)

    async def sleep(ctx: HookContext) -> None:
        await insert_job(ctx, "from-slow")
        await ctx.db.execute(text("SELECT pg_sleep(3)"))

    slow = Fake("slow", slot=10, action=sleep, returns=_text("too late"))
    after = Fake("after", slot=20, returns=_text("on time"))
    started = time.monotonic()
    result, jobs = run(settings, [slow, after])
    assert time.monotonic() - started < 2.5
    assert result is not None and result.context == "on time"
    assert jobs == 1  # only after-compose
