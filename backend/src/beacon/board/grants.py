"""Tool grants: the sharpest thing Beacon can do, kept narrow.

A grant lets a session skip Claude Code's permission prompt for one named
tool. That bypasses the one human checkpoint the session has, so every rule
here leans towards doing less (ported from v1's ``backend/permissions.py``):

1. **Named tools only.** ``normalise_tools`` refuses ``*``, globs and anything
   that is not a plain tool identifier, so there is no spelling of "allow
   everything". The match is exact string equality, never a pattern.
2. **Allow only.** There is no remote deny: without a grant the session
   already asks the human, which is the conservative outcome.
3. **Only while the work is held, and only briefly.** A grant is a row tied
   to one live assignment, with a TTL. Releasing the task, its session
   losing the lease, or the TTL passing each ends it.
4. **Two switches, both off by default:** the server's
   ``BEACON_PERMISSIONS_ENABLED`` and the reporter's ``BEACON_PERMISSIONS``.
   They are not the directive switches: sending a brief and skipping a
   permission prompt are different powers.

And the last guard is not here: the answer carries the granted tool beside
the hook output, and the reporter prints nothing unless it equals the tool
the hook asked about.
"""

import re
import secrets
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.auth.principals import Principal
from beacon.domain.tasks import HELD_TASK_STATUSES
from beacon.errors import Invalid
from beacon.models import Assignment, Task, ToolGrant

# A tool name as Claude Code spells it: `Bash`, `Edit`, `WebFetch`, or an MCP
# tool like `mcp__github__create_issue` (MCP server names may contain `-`).
# Anchored, so `*`, `Bash*`, `Bash(rm:*)`, `a b` and the empty string are all
# refused. There is deliberately no pattern syntax: a pattern is how "allow
# everything" gets in.
TOOL_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,127}$")

# Refused by name, so the error says what was tried rather than "malformed".
_BLANKET = frozenset({"*", "all", "any", "everything"})

MAX_TOOLS = 32


def check_tool(name: str) -> str:
    """``name`` if it is one exact tool name, else ``Invalid``."""
    if name.strip().lower() in _BLANKET:
        raise Invalid(f"{name!r} is not a tool: grant the tools this task needs by name")
    # fullmatch, not match: `$` in a pattern also matches before a trailing
    # newline, so "Bash\n" would otherwise pass.
    if not TOOL_NAME.fullmatch(name):
        raise Invalid(
            f"{name!r} is not a tool name (letters, digits, '_' and '-' only, no patterns)"
        )
    return name


def normalise_tools(tools: list[str] | None) -> list[str] | None:
    """Validate an allowlist and put it in its stored form, or raise ``Invalid``.

    ``None`` stays ``None`` ("this task grants nothing", the default), and is
    kept distinct from ``[]``: an empty list means someone considered the
    question and granted nothing. Surrounding spaces are dropped, duplicates
    collapsed and the order fixed, so two lists that mean the same thing are
    stored the same way.
    """
    if tools is None:
        return None
    if len(tools) > MAX_TOOLS:
        raise Invalid(f"at most {MAX_TOOLS} permitted tools")
    return sorted({check_tool(tool.strip()) for tool in tools})


def parse_tools(stored: object) -> list[str]:
    """Read ``tasks.permitted_tools`` back. Anything unexpected grants
    nothing rather than raising: on the ingest path the failure mode of a
    corrupt row must be "ask the human", never an error on every hook."""
    if not isinstance(stored, list):
        return []
    return [tool for tool in stored if isinstance(tool, str) and TOOL_NAME.fullmatch(tool)]


def new_grant(
    assignment_id: str,
    tool: str,
    actor: Principal,
    *,
    reason: Literal["assignment", "answer_permission"],
    now: datetime,
    ttl: timedelta,
) -> ToolGrant:
    return ToolGrant(
        grant_id=secrets.token_hex(8),
        assignment_id=assignment_id,
        tool=check_tool(tool),
        granted_at=now,
        expires_at=now + ttl,
        granted_by_kind=actor.kind,
        granted_by_id=actor.id,
        reason=reason,
    )


async def revoke_for_assignment(db: AsyncSession, assignment_id: str, now: datetime) -> None:
    """End every grant of a lease (it is being released)."""
    await db.execute(
        update(ToolGrant)
        .where(ToolGrant.assignment_id == assignment_id, ToolGrant.revoked_at.is_(None))
        .values(revoked_at=now)
    )


async def active(db: AsyncSession, assignment_id: str) -> list[ToolGrant]:
    """The grants of a lease that would allow a request right now."""
    rows = await db.scalars(
        select(ToolGrant)
        .where(
            ToolGrant.assignment_id == assignment_id,
            ToolGrant.revoked_at.is_(None),
            ToolGrant.expires_at > func.now(),
        )
        .order_by(ToolGrant.expires_at.desc())
    )
    return list(rows)


async def answer(
    db: AsyncSession, session_id: str, machine: str, tool_name: str | None
) -> str | None:
    """The tool to allow for this session's permission request, or None.

    None is the answer to every doubt (no tool name, not a plain tool name,
    no live lease, a task not held, a tool not on the allowlist, no live
    grant), and None means the human is asked, which is where an unanswered
    request belongs. One query, read and never consumed: the hook fires on
    every request, and a grant covers each of them until it expires.
    """
    if not tool_name or not TOOL_NAME.fullmatch(tool_name):
        return None
    granted: str | None = await db.scalar(
        select(ToolGrant.tool)
        .join(Assignment, Assignment.assignment_id == ToolGrant.assignment_id)
        .join(Task, Task.task_id == Assignment.task_id)
        .where(
            Assignment.session_id == session_id,
            Assignment.machine == machine,
            Assignment.released_at.is_(None),
            Task.status.in_(HELD_TASK_STATUSES),
            # Still on the allowlist (`?` is JSONB's "contains this string").
            # Removing a tool from the task ends its grants at once.
            Task.permitted_tools.has_key(tool_name),
            # Exact, case-sensitive equality: never a pattern.
            ToolGrant.tool == tool_name,
            ToolGrant.revoked_at.is_(None),
            ToolGrant.expires_at > func.now(),
        )
        .limit(1)
    )
    return granted
