"""The agent's own checks, made on this machine whatever Beacon sent
(defence in depth: a compromised server still cannot start a session
outside the allowed roots, with a shim, or past the concurrency limit)."""

from __future__ import annotations

import os
from pathlib import Path

from beacon_agent.actions.base import ActionFailed
from beacon_agent.procs import IS_WINDOWS


def allowed_cwd(cwd: str, roots: tuple[Path, ...]) -> Path:
    """``cwd`` resolved (symlinks followed), if it is an existing directory
    under one of ``roots`` (also resolved). ``Path.resolve()`` turns
    ``/src/app/../../etc`` or a symlink pointing out of a root into the real
    place it names, so the comparison is between real paths."""
    if not roots:
        raise ActionFailed(
            "cwd_not_allowed", "no allowed_roots are configured on this machine: nothing may start"
        )
    try:
        real = Path(cwd).resolve(strict=True)
    except (OSError, RuntimeError):
        raise ActionFailed("cwd_not_allowed", f"{cwd} does not exist on this machine") from None
    if not real.is_dir():
        raise ActionFailed("cwd_not_allowed", f"{cwd} is not a directory")
    for root in roots:
        try:
            real_root = root.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        # is_relative_to: True when `real` is `real_root` or inside it.
        if real.is_relative_to(real_root):
            return real
    raise ActionFailed("cwd_not_allowed", f"{cwd} is not under an allowed root")


def claude_executable(path: Path | None) -> str:
    """The configured claude, if it can be run as a native executable."""
    if path is None:
        raise ActionFailed("claude_missing", "claude_path is not configured on this machine")
    if IS_WINDOWS and path.suffix.lower() != ".exe":
        # A .cmd or .bat shim is run by cmd.exe, which re-parses its
        # arguments (the "BatBadBut" class of bugs): only the native exe.
        raise ActionFailed(
            "claude_missing",
            f"{path} is not claude.exe; .cmd/.bat shims are refused, point claude_path "
            "at the native executable",
        )
    if not path.is_file():
        raise ActionFailed("claude_missing", f"{path} does not exist")
    if not IS_WINDOWS and not os.access(path, os.X_OK):
        raise ActionFailed("claude_missing", f"{path} is not executable")
    return str(path)


def capacity(running: int, max_concurrent: int) -> None:
    if running >= max_concurrent:
        raise ActionFailed(
            "limit_reached", f"{running} sessions are running; this machine allows {max_concurrent}"
        )
