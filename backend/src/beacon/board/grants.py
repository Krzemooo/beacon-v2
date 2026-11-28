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

from beacon.errors import Invalid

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
