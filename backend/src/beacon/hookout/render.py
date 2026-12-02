"""Renderers: a tool-neutral ``HookResult`` -> the JSON one CLI understands.

Claude Code and omp (oh-my-pi) have renderers; other agent CLIs add one here. A tool without a
renderer is never answered: ``can_answer`` is false and the event gets a plain 204.

Claude Code shapes (hooks reference, re-checked 2026-11-25):

* ``SessionStart``, ``UserPromptSubmit``, ``Stop``:
  ``{"hookSpecificOutput": {"hookEventName": H, "additionalContext": text}}``.
  On ``Stop`` this *continues* the session (like ``decision: "block"``, with
  the same ``stop_hook_active`` guard and 8-continuation cap) but is shown
  as hook feedback, not an error. Beacon never emits ``decision: "block"``.
* ``PermissionRequest``:
  ``{"hookSpecificOutput": {"hookEventName": "PermissionRequest",
  "decision": {"behavior": "allow"}}}``. Allow-only: no ``deny``, and never
  ``updatedInput`` (rewrites the command) or ``updatedPermissions`` (writes
  lasting allow rules).

omp (its extension turns the answer into context for the session) gets the Claude Code shape for
the three context hooks, so the reporter's one allowlist covers both. It gets no
``PermissionRequest`` answer: omp keeps its own approval modes, and Beacon never answers a
permission prompt there.
"""

from collections.abc import Callable
from typing import Any

from beacon.hookout.compose import HookResult

# Hooks that may carry an answer, per tool. Every other hook (PreToolUse,
# PostToolUse, ...) never reaches the composer, which keeps the hottest
# hooks as cheap as before.
OUTPUT_HOOKS: dict[str, frozenset[str]] = {
    "claude-code": frozenset(["SessionStart", "UserPromptSubmit", "Stop", "PermissionRequest"]),
    "omp": frozenset(["SessionStart", "UserPromptSubmit", "Stop"]),
}

Renderer = Callable[[HookResult], dict[str, Any] | None]


def render_claude(result: HookResult) -> dict[str, Any] | None:
    if result.hook == "PermissionRequest":
        if result.grant is None:
            return None
        return {
            "hookSpecificOutput": {
                "hookEventName": "PermissionRequest",
                "decision": {"behavior": "allow"},
            }
        }
    if result.context is None:
        return None
    return {
        "hookSpecificOutput": {
            "hookEventName": result.hook,
            "additionalContext": result.context,
        }
    }


def render_omp(result: HookResult) -> dict[str, Any] | None:
    # Context only. A grant never reaches here (omp has no PermissionRequest answer); if one did,
    # it must not become text.
    if result.hook == "PermissionRequest" or result.context is None:
        return None
    return {
        "hookSpecificOutput": {
            "hookEventName": result.hook,
            "additionalContext": result.context,
        }
    }


RENDERERS: dict[str, Renderer] = {"claude-code": render_claude, "omp": render_omp}


def can_answer(tool: str, hook: str | None) -> bool:
    return hook is not None and hook in OUTPUT_HOOKS.get(tool, frozenset()) and tool in RENDERERS


def response_body(tool: str, result: HookResult) -> dict[str, Any] | None:
    """The ``/events`` response body, or None for "answer 204".

    The granted tool travels *beside* ``hook_output``, never inside it:
    ``hook_output`` is exactly what the CLI receives, and the reporter
    compares ``granted_tool`` with the hook's own ``tool_name`` before
    printing anything.
    """
    hook_output = RENDERERS[tool](result)
    if hook_output is None:
        return None
    body: dict[str, Any] = {"hook_output": hook_output}
    if result.grant is not None:
        body["granted_tool"] = result.grant
    return body
