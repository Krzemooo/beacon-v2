"""The agent's own checks, made on this machine whatever Beacon sent
(defence in depth: a compromised server still cannot start a session
outside the allowed roots, with a shim, or past the concurrency limit)."""

from __future__ import annotations

import os
from pathlib import Path, PurePath

from beacon_agent.actions.base import ActionFailed
from beacon_agent.procs import IS_WINDOWS


def _plain(path: str | Path) -> PurePath:
    """``path`` with ``.`` and ``..`` collapsed as text, without asking the
    filesystem anything."""
    return PurePath(os.path.normpath(str(path)))


def allowed_cwd(cwd: str, roots: tuple[Path, ...]) -> Path:
    """``cwd`` resolved (symlinks followed), if it is an existing directory
    under one of ``roots``.

    The path is checked as text first and the filesystem is only touched for
    a path that already sits under a root: resolving a hostile path could
    make the machine look up a network share (``\\\\server\\x`` on Windows)
    or wake an automounter. Then it is resolved, so ``..`` and symlinks
    pointing out of a root are judged by the real place they name, and
    checked again against the resolved roots."""
    if not roots:
        raise ActionFailed(
            "cwd_not_allowed", "no allowed_roots are configured on this machine: nothing may start"
        )
    if cwd.startswith(("\\\\", "//")):  # UNC shares and \\?\ device paths
        raise ActionFailed("cwd_not_allowed", f"{cwd!r}: network and device paths are refused")
    plain = _plain(cwd)
    real_roots = []
    for root in roots:
        try:
            real_roots.append(root.resolve(strict=True))
        except (OSError, RuntimeError):
            continue
    forms = [_plain(root) for root in roots] + [_plain(root) for root in real_roots]
    if not plain.is_absolute() or not any(plain.is_relative_to(form) for form in forms):
        raise ActionFailed("cwd_not_allowed", f"{cwd!r} is not under an allowed root")
    try:
        real = Path(plain).resolve(strict=True)
    except (OSError, RuntimeError):
        raise ActionFailed("cwd_not_allowed", f"{cwd!r} does not exist on this machine") from None
    if not real.is_dir():
        raise ActionFailed("cwd_not_allowed", f"{cwd!r} is not a directory")
    # is_relative_to: True when `real` is the root or inside it.
    if not any(real.is_relative_to(root) for root in real_roots):
        raise ActionFailed("cwd_not_allowed", f"{cwd!r} is not under an allowed root")
    return real


def tools_permitted(rules: tuple[str, ...] | list[str], permitted: tuple[str, ...]) -> None:
    """Every tool rule Beacon asked for must be one this machine's config
    lists, exactly. A rule such as ``Bash`` lets a session run commands
    without asking, so the machine decides which ones it accepts."""
    refused = [rule for rule in rules if rule not in permitted]
    if refused:
        raise ActionFailed(
            "invalid_params",
            f"tool rules not in this machine's allowed_tools: {', '.join(map(repr, refused))}",
        )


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
