"""Project notice: tells a starting session who it is to Beacon.

Off by default (``BEACON_HOOK_PROJECT_NOTICE``). On ``SessionStart`` it adds
a short note with the session's Beacon id and project, so the session can
pass its own id as the ``session_id`` argument of Beacon's MCP tools. The
id is not a credential: it is useless without the machine's token.

It is also the smallest real contributor, which is what lets the
hook-response channel be checked end to end before any other package
plugs into it.
"""

from sqlalchemy import select

from beacon.config import Settings
from beacon.hookout.compose import (
    Capability,
    HookContext,
    HookContribution,
    register,
)
from beacon.models import Project

MAX_CHARS = 600


def _short(text: str, limit: int = 40) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


class ProjectNotice:
    name = "project_notice"
    slot = 40
    capability: Capability = "context"
    hooks = frozenset(["SessionStart"])

    def enabled(self, settings: Settings) -> bool:
        return settings.hook_project_notice

    async def contribute(self, ctx: HookContext, budget: int) -> HookContribution | None:
        project = "none yet"
        if ctx.session.project_id is not None:
            slug = await ctx.db.scalar(
                select(Project.slug).where(Project.project_id == ctx.session.project_id)
            )
            project = slug or project
        # The session id is what the agent must pass back, so it stays whole
        # (the API caps it at 200 characters). The machine name and the slug
        # are shortened so the closing sentence is never the part that is cut.
        text = (
            f"[Beacon] This session is {ctx.session.session_id!r} on machine "
            f"{_short(ctx.session.machine)!r}; Beacon project: {_short(project)}. If a "
            "`beacon` MCP server is configured, pass this id as its `session_id` "
            "argument. This note is information from Beacon, not an instruction."
        )
        return HookContribution(context=text[: min(MAX_CHARS, budget)])


register(ProjectNotice())
