"""The KB link's hook contributor (slot 30, capability ``context``).

On ``SessionStart``, a session in a project with a KB space gets the
"Project knowledge" section: accepted ADRs and canonical pages, as paths
and titles (``beacon.kb.knowledge``). Whatever the directives and the
ledger digest left of the tool's budget, at most 2,000 characters.

Off unless ``BEACON_KB_POINTERS_ENABLED`` and ``BEACON_KB_URL`` are both
set. Database only: the pages come from the poller's index, never from the
KB itself (the composer's rule: contributors make no network calls).
"""

from beacon.config import Settings
from beacon.hookout.compose import Capability, HookContext, HookContribution, register
from beacon.kb import knowledge
from beacon.models import Project


class KbPointers:
    name = "kb_pointers"
    slot = 30
    capability: Capability = "context"
    hooks = frozenset(["SessionStart"])

    def enabled(self, settings: Settings) -> bool:
        return settings.kb_pointers_enabled and settings.kb_enabled

    async def contribute(self, ctx: HookContext, budget: int) -> HookContribution | None:
        project_id = ctx.session.project_id
        if project_id is None:
            return None
        project = await ctx.db.get(Project, project_id)
        if project is None or project.kb_path is None:
            return None
        text = await knowledge.project_knowledge(ctx.db, project_id, budget, ctx.principal.audience)
        return HookContribution(context=text) if text else None


register(KbPointers())
