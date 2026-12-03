"""The Board's hook-response contributors (see ``beacon/hookout/compose.py``).

* ``BoardDirectives`` (slot 10, capability ``directives``): delivers one
  directive per event, a task brief on ``SessionStart``/``Stop``, a
  withdrawal on ``UserPromptSubmit``, or an operator's reply on any of the
  three.
* ``BoardPermissions`` (slot 10, capability ``permissions``): on
  ``PermissionRequest``, allows exactly the asked tool when the session's
  live task allowlists it and a grant for it is live.

Both run inside the composer's SAVEPOINT with a statement timeout, so a
failure costs only their own output, never the event; they do database work
only.
"""

from beacon.board import directives, grants, service
from beacon.config import Settings
from beacon.hookout.compose import Capability, HookContext, HookContribution, register


class BoardDirectives:
    name = "board_directives"
    # First: a Board brief on Stop is exclusive, so it must run before
    # anything it would shut out.
    slot = 10
    capability: Capability = "directives"
    hooks = directives.ALL_DELIVERY_HOOKS

    def enabled(self, settings: Settings) -> bool:
        return settings.directives_enabled

    async def contribute(self, ctx: HookContext, budget: int) -> HookContribution | None:
        # The loop guard. Claude Code sets stop_hook_active when this Stop
        # follows one that a hook already kept going; continuing again would
        # chain one brief straight into the next. It waits for the next
        # ordinary Stop (or SessionStart) instead.
        if ctx.hook == "Stop" and ctx.stop_hook_active:
            return None
        session_id = ctx.session.session_id
        # Replay first: an event that already carried a directive gets the
        # same one again, never a second. (events.py replays the stored
        # answer before contributors run; this is the second line.)
        directive = await directives.replayed(ctx.db, ctx.event_id)
        if directive is not None and directive.session_id != session_id:
            return None
        if directive is None:
            directive = await service.deliver_next_directive(
                ctx.db, session_id, ctx.hook, ctx.event_id
            )
        if directive is None:
            return None
        return HookContribution(
            context=directives.render(directive, budget),
            # On Stop the brief or reply keeps the session going; nothing
            # else may ride along and dilute it.
            exclusive=ctx.hook == "Stop",
        )


class BoardPermissions:
    name = "board_permissions"
    slot = 10
    capability: Capability = "permissions"
    hooks = frozenset({"PermissionRequest"})

    def enabled(self, settings: Settings) -> bool:
        return settings.permissions_enabled

    async def contribute(self, ctx: HookContext, budget: int) -> HookContribution | None:
        tool = await grants.answer(
            ctx.db, ctx.session.session_id, ctx.session.machine, ctx.tool_name
        )
        if tool is None:
            return None
        # The composer sends this tool beside the hook output as
        # `granted_tool`; the reporter prints the allow only if it equals the
        # hook's own tool_name.
        return HookContribution(grant=tool)


register(BoardDirectives())
register(BoardPermissions())
