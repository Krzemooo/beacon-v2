#!/usr/bin/env python3
"""Beacon reporter: turns Claude Code hook events into Beacon events.

Runs as a subprocess on every hook (including every tool call), so it is
standard library only, starts fast, and **never** fails or blocks the session
it reports on: on the `report` path every error is swallowed and the exit
code is always 0. So on the `waiting` path, which omp's extension runs while
its session is idle to learn whether an operator's reply waits for it, and on
the `wake-watch` path, the detached watcher that `report` starts so that an
idle Claude Code session gets such a reply at once (see beacon_wake.py).

Setup on a new machine (the panel's "Add machine" gives you this command):

    curl -fsSL https://beacon.example/install.sh | sh -s -- <enrollment token>

which downloads this file and runs:

    python3 beacon_reporter.py install --beacon-url URL --enroll-token TOKEN

`install` copies this script, beacon-hook.sh and beacon_wake.py into ~/.beacon,
trades the token for this machine's own credential, and adds one hook entry per
hook type to ~/.claude/settings.json without touching anything else in it.
`uninstall` removes exactly those entries, and stops the wake-up watcher.

`install --omp` (opt-in) also sets up omp (oh-my-pi): it keeps beacon-omp.ts in ~/.beacon, copies
it to <omp agent dir>/extensions/beacon.ts and adds a `beacon` MCP server to <omp agent
dir>/mcp.json. `uninstall` removes only what it can recognise as its own there.

Configuration (read from the environment; beacon-hook.sh sources ~/.beacon/env):

    BEACON_URL                  where Beacon is
    BEACON_MACHINE              the name to report as (default: hostname)
    BEACON_TOKEN_FILE           this machine's token (default: ~/.beacon/token)
    BEACON_INGEST_SECRET        alternative to a token: the server's shared
                                secret, used to sign a token per session
    BEACON_TIMEOUT              seconds to wait for Beacon (default 2)
    BEACON_TRANSCRIPT=1         also send the last few conversation turns on
                                the hooks where a human is likely to look
    BEACON_HOOK_CONTEXT=0       do not accept context from Beacon (default: on;
                                BEACON_LEDGER_DIGEST is an older name for it)
    BEACON_DIRECTIVES=1         accept task briefs from Beacon's board
    BEACON_PERMISSIONS=1        let Beacon auto-allow a permission prompt for
                                a tool the current task was granted
    BEACON_TOOL                 which agent this is (default: claude-code); the
                                extension that reports omp sessions sets omp
    BEACON_OMP_CONTEXT=0        omp only: do not accept context from Beacon
                                (default: on)
    BEACON_OMP_DIRECTIVES=1     omp only: accept task briefs from Beacon's board
                                (default: off; omp never gets permission answers)
    BEACON_GIT=0                do not send the git remote, branch and HEAD
                                (default: sent, so Beacon can group sessions
                                by repository)
    BEACON_TLS_ALLOW_LEGACY_CA=1  accept a private CA without keyUsage
                                (Python 3.13+ refuses those by default)

Kept compatible with Python 3.9 and with Beacon v1's event format.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import hmac
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

HOME = Path.home()
DEFAULT_TARGET_DIR = HOME / ".beacon"
DEFAULT_SETTINGS = HOME / ".claude" / "settings.json"
HOOK_SCRIPT_NAME = "beacon-hook.sh"
LEDGER_CLI_FILES = ("beacon_log.py", "beacon-log.sh")
# omp (oh-my-pi) is reported by an extension: its source of truth is kept in ~/.beacon and installed
# into omp's extensions directory under the name omp discovers it by.
OMP_EXTENSION_SOURCE = "beacon-omp.ts"
OMP_EXTENSION_TARGET = "beacon.ts"
OMP_MCP_SERVER = "beacon"
# omp's own rule for a profile name; omp refuses to start with any other ("Invalid OMP profile").
OMP_PROFILE_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
OMP_RESERVED_NAME = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?", re.IGNORECASE)

BEACON_URL = os.environ.get("BEACON_URL", "http://127.0.0.1:8000")
MACHINE = os.environ.get("BEACON_MACHINE", "") or socket.gethostname()
TOKEN_FILE = Path(os.environ.get("BEACON_TOKEN_FILE", str(DEFAULT_TARGET_DIR / "token")))
INGEST_SECRET = os.environ.get("BEACON_INGEST_SECRET", "")
# HMAC tokens are minted and used within one hook run; five minutes covers
# clock skew between this machine and Beacon.
INGEST_TOKEN_TTL_SECONDS = 300
TRANSCRIPT_ENABLED = os.environ.get("BEACON_TRANSCRIPT", "") == "1"
GIT_ENABLED = os.environ.get("BEACON_GIT", "1") != "0"
DEFAULT_TOOL = "claude-code"
# The server accepts any 1-64 character name; this is the subset the reporter will send.
TOOL_NAME = re.compile(r"[A-Za-z0-9._-]{1,64}")
CACHE_FILE = Path(os.environ.get("BEACON_CACHE_FILE", str(DEFAULT_TARGET_DIR / "cache.json")))
# Where beacon_wake.py remembers the sessions it may wake (0700; it holds their inbox tokens).
WAKE_RUN_DIR = DEFAULT_TARGET_DIR / "run"
WAKE_MODULE_FILE = "beacon_wake.py"


def _float_env(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


# Every hook waits for this, so it stays short: a slow Beacon must not slow
# down the session. Claude Code's own hook timeout (HOOK_TIMEOUT_SECONDS) is
# the hard limit above it.
REQUEST_TIMEOUT_SECONDS = _float_env("BEACON_TIMEOUT", 2.0)
HOOK_TIMEOUT_SECONDS = 10
# `waiting` runs every few seconds while an omp session is idle and is killed
# by the extension soon after; a slow Beacon only means "ask again later", so
# it never waits longer than this, whatever BEACON_TIMEOUT says.
WAITING_TIMEOUT_SECONDS = 1.5

# Hook type -> status. Beacon derives the status from the hook name itself;
# this is sent too, for older servers. It is also the list of hooks that
# `install` wires up: one settings.json entry per key.
HOOK_STATUS = {
    "SessionStart": "idle",
    "UserPromptSubmit": "working",
    "PreToolUse": "working",
    "PostToolUse": "working",
    "PostToolUseFailure": "error",
    "Notification": "waiting",
    "PermissionRequest": "waiting",
    "Stop": "idle",
    "StopFailure": "error",
    "SessionEnd": "done",
}

# Hooks worth attaching conversation context to (when BEACON_TRANSCRIPT=1):
# the moments a human looks at the board. Not Pre/PostToolUse, which fire on
# every tool call.
TRANSCRIPT_HOOKS = frozenset(
    {"Stop", "StopFailure", "Notification", "PermissionRequest", "PostToolUseFailure"}
)
TRANSCRIPT_TAIL_BYTES = 256 * 1024
TRANSCRIPT_TURNS = 6
TRANSCRIPT_CHARS = 600


# --- report: the hot path ----------------------------------------------------


# Which field of a tool's input says what it is doing, most telling first: the first one that is
# present and non-empty wins. Only the input is ever used, never what the tool returned.
TOOL_DETAIL_KEYS = (
    "command",  # Bash
    "file_path",  # Read, Edit, Write
    "notebook_path",  # NotebookEdit
    "pattern",  # Grep, Glob
    "query",  # WebSearch
    "description",  # Task / Agent
)

# The longest message each hook sends. The server accepts up to 8000 characters per message
# (MESSAGE_LIMIT in backend/src/beacon/ingest/redaction.py); the finished answer is the one the
# board is read for, so it gets all of that.
TOOL_LIMIT = 1000
PROMPT_LIMIT = 2000
NOTIFICATION_LIMIT = 2000
STOP_LIMIT = 8000
CUT_MARKER = "…"


def clip(text: str, limit: int) -> str:
    """``text`` unchanged if it fits, else cut so that it ends in ``…`` and is still at most
    ``limit`` characters. The marker is part of the message, so the board can tell a cut message
    from a short one without knowing any limit."""
    return text if len(text) <= limit else text[: limit - 1] + CUT_MARKER


def build_message(hook_type: str, payload: dict[str, Any]) -> str | None:
    """A one-line description of what happened, for the board."""

    def tool_detail() -> str:
        tool_name = str(payload.get("tool_name") or "")
        tool_input = payload.get("tool_input") or {}
        detail = ""
        if isinstance(tool_input, dict):
            for key in TOOL_DETAIL_KEYS:
                if tool_input.get(key):
                    detail = str(tool_input[key])
                    break
        return clip(f"{tool_name}: {detail}", TOOL_LIMIT) if detail else tool_name

    if hook_type == "UserPromptSubmit":
        return clip(str(payload.get("prompt") or ""), PROMPT_LIMIT)
    # PostToolUse says the same as PreToolUse: the board shows the newest message, and once the
    # tool has finished that would otherwise be the bare tool name.
    if hook_type in ("PreToolUse", "PostToolUse", "PermissionRequest"):
        return tool_detail()
    if hook_type == "PostToolUseFailure":
        response = payload.get("tool_response")
        detail = response if isinstance(response, str) else json.dumps(response or {})
        return clip(f"{payload.get('tool_name', '')}: {detail}", TOOL_LIMIT)
    if hook_type == "Notification":
        message = payload.get("message")
        return clip(str(message), NOTIFICATION_LIMIT) if message is not None else None
    if hook_type == "Stop":
        return clip(str(payload.get("last_assistant_message") or ""), STOP_LIMIT)
    if hook_type == "StopFailure":
        return payload.get("error_type")
    return None


def _turn_text(message: dict[str, Any]) -> str:
    """The prose of one transcript message; tool calls and results are dropped."""
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts = [
        str(block.get("text", ""))
        for block in content
        if isinstance(block, dict) and block.get("type") == "text"
    ]
    return "\n".join(p for p in parts if p).strip()


def read_transcript(path: str | None) -> list[dict[str, str]] | None:
    """The last few prose turns of a Claude Code or omp transcript (JSONL), or None.

    Claude Code writes ``{"type": "user" | "assistant", "message": {...}}``; omp writes
    ``{"type": "message", "message": {"role": ...}}`` and also uses the role ``toolResult``,
    which is not a turn.

    Only the tail of the file is read: transcripts reach several megabytes.
    """
    if not path:
        return None
    try:
        file = Path(path)
        size = file.stat().st_size
        with file.open("rb") as handle:
            if size > TRANSCRIPT_TAIL_BYTES:
                handle.seek(size - TRANSCRIPT_TAIL_BYTES)
                handle.readline()  # discard the partial line we landed in
            raw = handle.read().decode("utf-8", "replace")
    except (OSError, ValueError):
        return None

    turns: list[dict[str, str]] = []
    for line in raw.splitlines():
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):  # deep nesting raises RecursionError
            continue
        if not isinstance(entry, dict) or entry.get("type") not in ("user", "assistant", "message"):
            continue
        message = entry.get("message")
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or entry["type"])
        if role not in ("user", "assistant"):
            continue
        text = _turn_text(message)
        if text:
            turns.append({"role": role, "text": text[:TRANSCRIPT_CHARS]})
    return turns[-TRANSCRIPT_TURNS:] or None


def tmux_capture() -> dict[str, str] | None:
    """The last lines of this session's tmux pane, if it runs in tmux."""
    pane = os.environ.get("TMUX_PANE")
    if not pane:
        return None
    try:
        out = subprocess.run(
            ["tmux", "capture-pane", "-p", "-t", pane, "-S", "-20"],
            capture_output=True,
            text=True,
            timeout=1,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return {"target": pane, "capture": out.stdout[-2000:]}


# --- git context -------------------------------------------------------------
#
# Beacon groups sessions by repository, so every event carries the repo's
# remote URL, and the hooks a human looks at also carry the branch and HEAD.
# This runs on *every* hook, including every tool call, so it must be cheap:
# each git call is capped at 300 ms and the answers are cached per working
# directory in ~/.beacon/cache.json (the remote for 10 minutes, branch and
# HEAD for 30 seconds). "Not a git repository" is cached too, or a session
# outside a repo would run git on every single tool call.

GIT_TIMEOUT_SECONDS = 0.3
REMOTE_TTL_SECONDS = 600
HEAD_TTL_SECONDS = 30
GIT_HEAD_HOOKS = frozenset(["SessionStart", "UserPromptSubmit", "Stop"])
CACHE_MAX_ENTRIES = 200


def run_git(cwd: str, *args: str) -> str | None:
    """One git command's trimmed output, or None on any failure: no git
    binary, not a repository, no such remote, or slower than the cap."""
    try:
        out = subprocess.run(
            ["git", "-C", cwd, *args],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return out.stdout.strip() or None


def strip_userinfo(url: str | None) -> str | None:
    """The URL without a user or password: ``https://user:token@host/x``
    becomes ``https://host/x``. The token would otherwise be sent to Beacon
    and written to the cache. scp-like remotes (``git@host:x``) carry only
    a user name, never a secret, and are returned unchanged."""
    if not url or "://" not in url:
        return url
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port  # raises ValueError for a malformed port
    except ValueError:
        return None
    if parts.username is None and parts.password is None:
        return url
    host = parts.hostname or ""
    if ":" in host:  # an IPv6 address needs its brackets back
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port is not None else host
    return urllib.parse.urlunsplit(parts._replace(netloc=netloc))


def load_cache(path: Path) -> dict[str, Any]:
    """The cache, or an empty one if it is missing or unreadable. A corrupt
    cache only costs a few git calls, never an error."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_cache(path: Path, cache: dict[str, Any]) -> None:
    if len(cache) > CACHE_MAX_ENTRIES:
        # Keep the directories used most recently.
        newest = sorted(cache.items(), key=lambda item: _number(item[1], "remote_at"), reverse=True)
        cache = dict(newest[:CACHE_MAX_ENTRIES])
    # contextlib.suppress(X): "run this block, and if it raises X, carry on".
    # A read-only home only means no cache.
    with contextlib.suppress(OSError):
        write_private(path, json.dumps(cache, sort_keys=True))


def _number(entry: Any, key: str) -> float:
    value = entry.get(key) if isinstance(entry, dict) else None
    return float(value) if isinstance(value, (int, float)) else 0.0


def git_info(
    cwd: str | None, hook_type: str, now: float | None = None, cache_path: Path = CACHE_FILE
) -> dict[str, str]:
    """``git_remote`` / ``git_branch`` / ``git_head`` for this event, leaving
    out whatever is unknown. Never raises for git or cache problems."""
    if not cwd:
        return {}
    now = time.time() if now is None else now
    cache = load_cache(cache_path)
    entry = cache.get(cwd)
    if not isinstance(entry, dict):
        entry = {}
    dirty = False

    if now - _number(entry, "remote_at") >= REMOTE_TTL_SECONDS:
        entry["remote"] = strip_userinfo(run_git(cwd, "remote", "get-url", "origin"))
        entry["remote_at"] = now
        dirty = True

    if (
        hook_type in GIT_HEAD_HOOKS
        and entry.get("remote")
        and now - _number(entry, "head_at") >= HEAD_TTL_SECONDS
    ):
        entry["branch"] = run_git(cwd, "rev-parse", "--abbrev-ref", "HEAD")
        entry["head"] = run_git(cwd, "rev-parse", "--short", "HEAD")
        entry["head_at"] = now
        dirty = True

    if dirty:
        cache[cwd] = entry
        save_cache(cache_path, cache)

    info: dict[str, str] = {}
    for key, field in (("remote", "git_remote"), ("branch", "git_branch"), ("head", "git_head")):
        value = entry.get(key)
        if isinstance(value, str) and value:
            info[field] = value
    return info


def mint_ingest_token(machine: str, session_id: str, secret: str, now: float | None = None) -> str:
    """A token valid only for this machine's `session_id`, for five minutes.

    A copy of Beacon's `beacon/ingest/hmac_tokens.py` (this file cannot import
    Beacon). Both must stay byte-identical; Beacon's test suite checks it.
    """
    expires_at = int(time.time() if now is None else now) + INGEST_TOKEN_TTL_SECONDS
    raw = f"{machine}|{session_id}|{expires_at}".encode()
    payload = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    signature = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"v1.{payload}.{signature}"


def tls_context() -> Any:
    """None (urllib's defaults) unless BEACON_TLS_ALLOW_LEGACY_CA=1.

    That flag clears only VERIFY_X509_STRICT, which Python 3.13 turned on by
    default and which rejects a CA certificate without a keyUsage extension,
    common for older self-made CAs. The chain and hostname are still checked.
    """
    if os.environ.get("BEACON_TLS_ALLOW_LEGACY_CA", "") not in ("1", "true", "yes"):
        return None
    import ssl

    context = ssl.create_default_context()
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return context


def _request(
    method: str,
    url: str,
    body: dict[str, Any] | None = None,
    token: str | None = None,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, bytes]:
    headers = {"Content-Type": "application/json", **(extra_headers or {})}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(
        request, timeout=REQUEST_TIMEOUT_SECONDS, context=tls_context()
    ) as response:
        return response.status, response.read()


def credential(session_id: str) -> str | None:
    """The token to send for ``session_id``, or None when there is none.

    The machine's own token is preferred; the shared secret is for machines
    set up the Beacon v1 way, and signs a token for this one session.
    """
    if TOKEN_FILE.is_file():
        return TOKEN_FILE.read_text().strip()
    if INGEST_SECRET:
        return mint_ingest_token(MACHINE, session_id, INGEST_SECRET)
    return None


def reporting_tool(env: Any = None) -> str:
    """The agent this run reports for: ``BEACON_TOOL`` if it is a valid name, else Claude Code."""
    env = os.environ if env is None else env
    name = env.get("BEACON_TOOL") or ""
    return name if TOOL_NAME.fullmatch(name) else DEFAULT_TOOL


# An agent that cannot run a hook script at the moment of the event (omp's extension queues them)
# may say when the event happened. The value is untrusted, so only a plausible one is used.
TIMESTAMP_MAX_AHEAD = timedelta(hours=24)
TIMESTAMP_MAX_AGE = timedelta(days=7)


def event_timestamp(payload: dict[str, Any], now: datetime | None = None) -> str:
    """``beacon_timestamp`` from the payload as an ISO-8601 UTC string when it is a valid,
    timezone-aware datetime within the last 7 days and the next 24 hours; otherwise now."""
    now = now or datetime.now(timezone.utc)
    value = payload.get("beacon_timestamp")
    if isinstance(value, str):
        # Python 3.9's fromisoformat does not know the "Z" suffix that JavaScript writes.
        text = value.strip()
        if text[-1:] in ("Z", "z"):
            text = text[:-1] + "+00:00"
        try:
            moment = datetime.fromisoformat(text)
            if moment.tzinfo is not None and moment.utcoffset() is not None:
                moment = moment.astimezone(timezone.utc)
                if now - TIMESTAMP_MAX_AGE <= moment <= now + TIMESTAMP_MAX_AHEAD:
                    return moment.isoformat()
        except (ValueError, OverflowError):
            pass
    return now.isoformat()


def build_event(hook_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    cwd = payload.get("cwd")
    event: dict[str, Any] = {
        "event_id": str(uuid.uuid4()),
        "machine": MACHINE,
        "tool": reporting_tool(),
        "session_id": str(payload.get("session_id") or "unknown"),
        "project": Path(cwd).name if cwd else None,
        "cwd": cwd,
        "hook_event_name": hook_type,
        "status": HOOK_STATUS[hook_type],
        "tool_name": payload.get("tool_name") if hook_type == "PermissionRequest" else None,
        "message": build_message(hook_type, payload),
        "permission_mode": payload.get("permission_mode"),
        "timestamp": event_timestamp(payload),
    }
    if hook_type == "Stop":
        # True when this Stop follows a Stop hook that already kept the
        # session going; Beacon uses it to avoid continuation loops.
        event["stop_hook_active"] = payload.get("stop_hook_active") is True
    if GIT_ENABLED:
        # Git context is a nicety; on any surprise the event goes out without it.
        with contextlib.suppress(Exception):
            event.update(git_info(cwd, hook_type))
    tmux = tmux_capture()
    if tmux:
        event["tmux"] = tmux
    if TRANSCRIPT_ENABLED and hook_type in TRANSCRIPT_HOOKS:
        transcript = read_transcript(payload.get("transcript_path"))
        if transcript:
            event["transcript"] = transcript
    return event


# --- hook output: the one thing this script prints on the report path -------
#
# Beacon may answer an event with JSON for Claude Code (a task brief, a note,
# a permission decision). Claude Code acts on whatever a hook prints, so this
# is the last line of defence: the answer is checked against an allowlist of
# exact shapes, and anything else, for any reason, prints nothing. Printing
# nothing is always safe: Claude Code carries on as if Beacon did not exist.

CONTEXT_HOOKS = frozenset(["SessionStart", "UserPromptSubmit", "Stop"])
MAX_CONTEXT_CHARS = 10_000
ALLOW = {
    "hookSpecificOutput": {
        "hookEventName": "PermissionRequest",
        "decision": {"behavior": "allow"},
    }
}


def _switch(env: Any, name: str, default: bool) -> bool:
    value = env.get(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def capabilities(env: Any = None) -> list[str]:
    """What this machine lets Beacon do, from ~/.beacon/env.

    ``context`` (notes and digests: text only) is on unless turned off;
    ``directives`` and ``permissions`` change what a session does, so they
    stay off until this machine's owner turns them on.

    omp has switches of its own (``BEACON_OMP_CONTEXT``, ``BEACON_OMP_DIRECTIVES``) because
    ~/.beacon/env holds Claude Code's; omp never gets ``permissions``, it keeps its own
    approval modes.
    """
    env = os.environ if env is None else env
    caps = []
    if reporting_tool(env) == "omp":
        if _switch(env, "BEACON_OMP_CONTEXT", True):
            caps.append("context")
        if _switch(env, "BEACON_OMP_DIRECTIVES", False):
            caps.append("directives")
        return caps
    legacy = _switch(env, "BEACON_LEDGER_DIGEST", True)
    if _switch(env, "BEACON_HOOK_CONTEXT", legacy):
        caps.append("context")
    if _switch(env, "BEACON_DIRECTIVES", False):
        caps.append("directives")
    if _switch(env, "BEACON_PERMISSIONS", False):
        caps.append("permissions")
    return caps


def checked_output(
    hook_type: str, payload: dict[str, Any], answer: Any, caps: list[str]
) -> dict[str, Any] | None:
    """The ``hook_output`` from Beacon's answer if it is exactly an allowed
    shape for this hook, else None.

    Every check is a refusal looking for a reason to fire (v1's stance).
    ``json.loads`` gives back arbitrary JSON, so each value is re-checked
    with ``isinstance`` before it is trusted.
    """
    if not isinstance(answer, dict) or not set(answer.keys()) <= {"hook_output", "granted_tool"}:
        return None
    output = answer.get("hook_output")
    if not isinstance(output, dict):
        return None

    if hook_type == "PermissionRequest":
        # Exactly "allow", nothing more: `updatedInput` would rewrite the
        # command and `updatedPermissions` would write lasting allow rules.
        if "permissions" not in caps or output != ALLOW:
            return None
        # Claude Code's answer names no tool, so Beacon says which tool it is
        # granting beside it; a grant for Edit can never approve a Bash call.
        granted = answer.get("granted_tool")
        asked = payload.get("tool_name")
        if not isinstance(granted, str) or not isinstance(asked, str) or granted != asked:
            return None
        return output

    # Context: text for the session, on the hooks that accept it. Either
    # local switch admits text (a brief is text too); the server decides
    # which contributors ran from the same header.
    if "context" not in caps and "directives" not in caps:
        return None
    if hook_type not in CONTEXT_HOOKS or "granted_tool" in answer:
        return None
    if set(output.keys()) != {"hookSpecificOutput"}:
        return None
    specific = output["hookSpecificOutput"]
    if not isinstance(specific, dict) or set(specific.keys()) != {
        "hookEventName",
        "additionalContext",
    }:
        return None
    text = specific["additionalContext"]
    if specific["hookEventName"] != hook_type or not isinstance(text, str):
        return None
    if not text or len(text) > MAX_CONTEXT_CHARS:
        return None
    return output


def send_event(args: argparse.Namespace, payload: dict[str, Any]) -> bool:
    """Report the hook to Beacon; True when Beacon's answer was printed for Claude Code."""
    event = build_event(args.hook_type, payload)
    token = credential(event["session_id"])
    if token is None:
        return False  # no credential at all: nothing to do

    caps = capabilities()
    # Asking for an answer only when this machine will act on one: Beacon
    # claims a task brief when it answers, so a brief sent to a reporter that
    # then drops it would be lost.
    headers = {"X-Beacon-Hook-Output": ",".join(caps)} if caps else None
    status, body = _request("POST", f"{args.beacon_url.rstrip('/')}/events", event, token, headers)
    if status != 200:
        return False  # 204: nothing to say, the common case

    try:
        output = checked_output(args.hook_type, payload, json.loads(body), caps)
    except ValueError:
        return False
    if output is None:
        return False
    # The only write to stdout on this path: Claude Code reads it as the
    # hook's answer, so nothing else may ever be printed here.
    print(json.dumps(output))
    return True


def cmd_report(args: argparse.Namespace) -> None:
    if args.hook_type not in HOOK_STATUS:
        return  # a hook Beacon does not track
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return
    if not isinstance(payload, dict):
        return

    # The wake-up watcher must learn at once that a session got busy, but that it is idle only
    # after this hook's own answer: a Stop's answer may bring the reply itself, or go on with
    # the turn.
    wake = wake_module()
    late = wake is not None and args.hook_type in wake.IDLE_HOOKS
    if not late:
        note_for_wake(wake, args, payload, continues=False)
    printed = False
    try:
        printed = send_event(args, payload)
    finally:
        if late:
            note_for_wake(wake, args, payload, continues=printed)


# --- wake-up: an idle Claude Code session gets a waiting reply at once ----------
# The logic lives in beacon_wake.py; this is the glue: which sessions qualify, and where the
# watcher's questions go (`beacon-hook.sh @waiting`: the `waiting` logic below, never a copy).


def wake_module() -> Any:
    """beacon_wake, or None: an install from before it, or a system without fcntl (Windows)."""
    try:
        import fcntl  # noqa: F401 (only whether it exists)

        import beacon_wake
    except ImportError:
        return None
    return beacon_wake


def note_for_wake(
    wake: Any, args: argparse.Namespace, payload: dict[str, Any], continues: bool
) -> None:
    """Tell beacon_wake what this hook says about its session, and start the watcher when the
    session is now idle. Never fails the hook: any error only means no wake-up."""
    if wake is None:
        return
    with contextlib.suppress(Exception):
        # beacon-hook.sh passes on its parent, the Claude Code process that runs the hook.
        # isascii(): isdigit() also accepts digits int() cannot read, like "²".
        pid_text = os.environ.get("BEACON_AGENT_PID", "")
        valid = pid_text.isascii() and pid_text.isdigit() and int(pid_text) > 1
        agent_pid = int(pid_text) if valid else None
        wanted = reporting_tool() == DEFAULT_TOOL and "directives" in capabilities()
        idle = wake.note_hook(
            WAKE_RUN_DIR,
            args.hook_type,
            payload,
            os.environ,
            wanted=wanted,
            agent_pid=agent_pid,
            continues=continues,
        )
        if idle:
            argv = [sys.executable, str(Path(__file__).resolve()), "wake-watch"]
            wake.ensure_watcher(WAKE_RUN_DIR, argv, os.environ)  # it keeps an allowlist only


def cmd_wake_watch(args: argparse.Namespace) -> None:
    """The detached watcher `report` starts; runs until no session needs it."""
    wake = wake_module()
    if wake is None:
        return
    hook = Path(__file__).resolve().parent / HOOK_SCRIPT_NAME

    def waiting(session_id: str) -> list[str]:
        return list(wake.ask_hook(hook, session_id, os.environ))

    wake.watch(WAKE_RUN_DIR, waiting)


# --- waiting: has the operator replied to this idle session? -----------------
# An idle session reports no hooks, so a reply waits for whatever the user types
# next. omp's extension asks this while its session is idle and, when a reply
# waits, starts a turn whose UserPromptSubmit hook brings the reply in the usual
# way. Beacon answers with reply ids only, never their text.

MAX_SESSION_ID = 200  # Beacon's own bound
MAX_WAITING = 10  # Beacon never names more
REPLY_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
# A real answer is ten short ids; anything longer is not Beacon's answer.
MAX_WAITING_ANSWER_BYTES = 64 * 1024


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuses every redirect (urllib then raises HTTPError): following one
    would send this machine's token on to wherever it points."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _fetch_waiting(url: str, token: str) -> bytes | None:
    """The body of Beacon's 200 answer, or None for any other status and
    for a body longer than any real answer. Raises on network errors."""
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=tls_context()), _NoRedirect()
    )
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    timeout = min(REQUEST_TIMEOUT_SECONDS, WAITING_TIMEOUT_SECONDS)
    with opener.open(request, timeout=timeout) as response:
        if response.status != 200:
            return None
        # One byte past the limit tells "too long" from "exactly the limit".
        body: bytes = response.read(MAX_WAITING_ANSWER_BYTES + 1)
    return body if len(body) <= MAX_WAITING_ANSWER_BYTES else None


def checked_waiting(answer: Any) -> list[str]:
    """The reply ids in Beacon's answer if it has exactly the expected shape, else []."""
    if not isinstance(answer, dict) or set(answer.keys()) != {"message_ids"}:
        return []
    ids = answer["message_ids"]
    if not isinstance(ids, list) or len(ids) > MAX_WAITING:
        return []
    if not all(isinstance(i, str) and REPLY_ID.fullmatch(i) for i in ids):
        return []
    return ids


def waiting_replies(beacon_url: str, payload: Any) -> list[str]:
    """Ids of the operator's replies waiting for the session in ``payload``.

    [] without asking when this machine does not accept directives (the
    session's hooks would not carry the reply), when the session id is
    unusable, or when there is no credential.
    """
    if "directives" not in capabilities():
        return []
    session_id = payload.get("session_id") if isinstance(payload, dict) else None
    if not isinstance(session_id, str) or not 0 < len(session_id) <= MAX_SESSION_ID:
        return []
    token = credential(session_id)
    if token is None:
        return []
    url = "{}/api/sessions/{}/waiting-replies?{}".format(
        beacon_url.rstrip("/"),
        urllib.parse.quote(session_id, safe=""),
        urllib.parse.urlencode({"machine": MACHINE}),
    )
    body = _fetch_waiting(url, token)
    if body is None:
        return []
    return checked_waiting(json.loads(body))


def print_waiting(ids: list[str]) -> None:
    # The only write to stdout on this path, always exactly one line.
    print(json.dumps({"waiting": ids}))


def cmd_waiting(args: argparse.Namespace) -> None:
    """Read ``{"session_id": ...}`` from stdin and print ``{"waiting": [ids]}``."""
    try:
        ids = waiting_replies(args.beacon_url, json.load(sys.stdin))
    except Exception:
        # Beacon down or refusing (urllib raises on 4xx/5xx), a bad answer, a
        # broken stdin: the extension only needs to know nothing is waiting.
        ids = []
    print_waiting(ids)


def cmd_mcp_headers(args: argparse.Namespace) -> None:
    """Print this machine's auth header as JSON, for Claude Code's MCP
    ``headersHelper``. The token stays in ~/.beacon/token (mode 0600)
    instead of being copied into ~/.claude.json."""
    if not TOKEN_FILE.is_file():
        raise InstallError(f"no machine token at {TOKEN_FILE}; enroll this machine first")
    token = TOKEN_FILE.read_text().strip()
    print(json.dumps({"Authorization": f"Bearer {token}"}))


# --- install / uninstall: one-time setup, allowed to be loud -----------------


class InstallError(Exception):
    """Setup failed in a way the user must see."""


def _home_relative(path: Path) -> str:
    """How a path is written into settings.json: `~/...` when that is safe
    to leave unquoted, else a shell-quoted absolute path."""
    text = str(path)
    home = str(HOME)
    if text.startswith(home + os.sep):
        short = "~" + text[len(home) :]
        if all(c.isalnum() or c in "._-/~" for c in short):
            return short
    if all(c.isalnum() or c in "._-/" for c in text):
        return text
    return _shell_quote(text)


def _is_beacon_entry(entry: object, hook_script: Path) -> bool:
    """True only for a hook entry that runs *this* installed hook script.

    Matching on the exact script path (in any of its spellings) means
    uninstall never removes wiring somebody else added.
    """
    if not isinstance(entry, dict) or entry.get("type") != "command":
        return False
    command = entry.get("command")
    if not isinstance(command, str):
        return False
    spellings = {str(hook_script), _home_relative(hook_script)}
    text = str(hook_script)
    if text.startswith(str(HOME) + os.sep):
        rest = text[len(str(HOME)) :]
        spellings.update({"~" + rest, "$HOME" + rest})
    return any(spelling in command for spelling in spellings)


def strip_beacon_entries(settings: dict[str, Any], hook_script: Path) -> int:
    """Remove every hook entry that runs `hook_script`, in place.

    Empty matcher groups and hook types emptied by the removal are pruned too,
    so install followed by uninstall leaves settings.json as it was.
    """
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return 0
    removed_total = 0
    for hook_type in list(hooks):
        groups = hooks[hook_type]
        if not isinstance(groups, list):
            continue
        removed_here = 0
        kept_groups = []
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                kept_groups.append(group)
                continue
            kept = [e for e in group["hooks"] if not _is_beacon_entry(e, hook_script)]
            dropped = len(group["hooks"]) - len(kept)
            if dropped == 0:
                kept_groups.append(group)
                continue
            removed_here += dropped
            # Keep a group that still has hooks, or other keys (a matcher).
            if kept or len(group) > 1:
                group["hooks"] = kept
                kept_groups.append(group)
        if removed_here:
            removed_total += removed_here
            if kept_groups:
                hooks[hook_type] = kept_groups
            else:
                del hooks[hook_type]
    if removed_total and not hooks:
        del settings["hooks"]
    return removed_total


def add_beacon_entries(settings: dict[str, Any], hook_script: Path) -> list[str]:
    """Add one entry per hook type, each in its own matcher group, so no
    existing object is edited. Returns the hook types that were skipped."""
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise InstallError('"hooks" in settings.json is not an object; refusing to rewrite it.')
    skipped = []
    command = _home_relative(hook_script)
    for hook_type in HOOK_STATUS:
        groups = hooks.setdefault(hook_type, [])
        if not isinstance(groups, list):
            skipped.append(hook_type)
            continue
        groups.append(
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": f"{command} {hook_type}",
                        "timeout": HOOK_TIMEOUT_SECONDS,
                    }
                ]
            }
        )
    return skipped


def read_settings(path: Path) -> dict[str, Any]:
    if not path.exists() or path.stat().st_size == 0:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise InstallError(f"{path} is not valid JSON ({exc}); refusing to rewrite it.") from exc
    if not isinstance(data, dict):
        raise InstallError(f"{path} does not contain a JSON object; refusing to rewrite it.")
    return data


def write_atomic(path: Path, text: str, mode: int) -> None:
    """Write to a temp file, fsync, rename: an interrupted run leaves the old
    file or the new one, never half of one (Claude Code would not start)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        mode = path.stat().st_mode & 0o777
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if tmp.exists():
            tmp.unlink()
        raise


def write_private(path: Path, text: str) -> None:
    """``write_atomic`` for a file that holds a credential: always 0600, even
    when an older install left a wider mode on the file being replaced."""
    write_atomic(path, text, 0o600)
    path.chmod(0o600)


def write_settings(path: Path, settings: dict[str, Any]) -> None:
    # ensure_ascii=False keeps existing non-ASCII text as itself, so the only
    # visible change in a diff is the added entries.
    write_atomic(path, json.dumps(settings, indent=2, ensure_ascii=False) + "\n", 0o600)


def backup(path: Path) -> Path | None:
    if not path.exists():
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = path.with_name(f"{path.name}.beacon-backup-{stamp}")
    counter = 1
    while dest.exists():
        dest = path.with_name(f"{path.name}.beacon-backup-{stamp}.{counter}")
        counter += 1
    shutil.copy2(path, dest)
    return dest


def _shell_quote(value: str) -> str:
    return "'" + value.replace("'", "'\"'\"'") + "'"


def merge_env_file(path: Path, values: dict[str, str]) -> None:
    """Set `values` in the env file (shell syntax, sourced by beacon-hook.sh),
    keeping every other line, such as the user's own settings and comments."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    out: list[str] = []
    seen: set[str] = set()
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line else ""
        if key in values:
            seen.add(key)
            out.append(f"{key}={_shell_quote(values[key])}")
        else:
            out.append(line)
    if not out:
        out = ["# Beacon reporter settings for this machine. Mode 0600; holds a credential."]
    out += [f"{key}={_shell_quote(value)}" for key, value in values.items() if key not in seen]
    write_private(path, "\n".join(out) + "\n")


def copy_into(src: Path, dst: Path) -> None:
    if not src.is_file():
        raise InstallError(
            f"{src} not found; keep beacon_reporter.py and {HOOK_SCRIPT_NAME} together."
        )
    if not (dst.exists() and src.resolve() == dst.resolve()):
        shutil.copyfile(src, dst)
    dst.chmod(0o700)


def enroll(beacon_url: str, enroll_token: str, machine: str) -> str:
    """Trade a one-time enrollment token for this machine's reporter token."""
    body = {"token": enroll_token, "machine": machine, "hostname": socket.gethostname()}
    try:
        _, raw = _request("POST", f"{beacon_url}/enroll", body)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise InstallError(f"Beacon refused the enrollment ({exc.code}): {detail}") from exc
    data = json.loads(raw)
    token = data.get("token") if isinstance(data, dict) else None
    if not token:
        raise InstallError(f"{beacon_url}/enroll returned no token")
    return str(token)


def verify(beacon_url: str, token: str, machine: str) -> None:
    """Prove the credential works, because a hook never will say: the report
    path swallows every error, so a broken setup is just an empty board."""
    try:
        _, raw = _request("GET", f"{beacon_url}/machine", token=token)
        name = json.loads(raw).get("machine")
    except Exception as exc:
        raise InstallError(f"installed, but Beacon does not accept the credential: {exc}") from exc
    if name != machine:
        raise InstallError(f"installed, but the credential is for {name!r}, not {machine!r}")
    print(f"Verified: {beacon_url} accepts this machine as {machine!r}.")


# --- omp (oh-my-pi): opt-in, `install --omp` ----------------------------------
#
# Nothing here runs unless `--omp` is given (install) or finds something of ours (uninstall).


def omp_agent_dir(explicit: str | None = None, env: Any = None) -> Path:
    """omp's user-level config directory, by omp's own rules (its docs: "Configuration Discovery").

    ``--omp-dir`` wins. Otherwise the profile decides (``OMP_PROFILE``, else ``PI_PROFILE``;
    ``default`` or empty is the default profile): a named profile lives in
    ``<root>/profiles/<name>/agent``, the default profile in ``<root>/agent``, and only the default
    profile honours ``PI_CODING_AGENT_DIR``. ``<root>`` is ``~/.omp`` unless ``PI_CONFIG_DIR``
    names another directory, which omp always takes as relative to the home. XDG relocation only
    moves omp's data, state and cache, not this directory.
    """
    if explicit:
        return Path(explicit).expanduser()
    env = os.environ if env is None else env
    # omp joins PI_CONFIG_DIR to the home even when it is absolute (Node's path.join); Path's
    # `/` would let an absolute value replace the home instead.
    root = HOME / (env.get("PI_CONFIG_DIR") or ".omp").lstrip("/")
    profile = env["OMP_PROFILE"] if "OMP_PROFILE" in env else env.get("PI_PROFILE", "")
    profile = profile.strip()
    if profile and profile != "default":
        # omp's rule also keeps the name one path component inside <root>/profiles.
        if (
            not OMP_PROFILE_NAME.fullmatch(profile)
            or profile.endswith(".")
            or OMP_RESERVED_NAME.fullmatch(profile)
        ):
            raise InstallError(f"{profile!r} is not a profile name omp accepts; pass --omp-dir.")
        return root / "profiles" / profile / "agent"
    if env.get("PI_CODING_AGENT_DIR"):
        return Path(env["PI_CODING_AGENT_DIR"]).expanduser()
    return root / "agent"


def omp_token_path(target_dir: Path) -> Path:
    """Where this machine's token is, spelled the same way at install and uninstall."""
    return Path(os.path.abspath(target_dir / "token"))


def omp_header_command(token_file: Path) -> str:
    """A shell command that prints exactly ``Bearer <token>`` and nothing else, from any
    directory. omp runs a header value that starts with ``!`` and uses its trimmed output, so the
    token never lands in mcp.json. A missing or empty token file fails the command: omp then
    leaves the header out instead of sending ``Bearer`` with nothing after it."""
    path = _shell_quote(str(token_file))
    return f't=$(cat {path} 2>/dev/null) && [ -n "$t" ] && printf \'Bearer %s\' "$t"'


def omp_mcp_entry(beacon_url: str, token_file: Path) -> dict[str, Any]:
    return {
        "type": "http",
        "url": f"{beacon_url}/mcp",
        "headers": {"Authorization": "!" + omp_header_command(token_file)},
    }


def _is_beacon_mcp_entry(entry: object, token_file: Path) -> bool:
    """True for an MCP entry this installer wrote: the same three keys, and the header command
    for this machine's token. The URL is not compared, so a re-install against a moved Beacon
    still recognises it; an entry somebody edited (an extra key) is theirs."""
    if not isinstance(entry, dict) or set(entry) != {"type", "url", "headers"}:
        return False
    wanted = {"Authorization": "!" + omp_header_command(token_file)}
    return entry["type"] == "http" and isinstance(entry["url"], str) and entry["headers"] == wanted


def _omp_mcp_state(path: Path, token_file: Path) -> tuple[dict[str, Any], dict[str, Any], Any]:
    """mcp.json, its ``mcpServers`` and our current entry (None if absent). Raises when the file
    cannot be edited without risking the user's own content."""
    doc = read_settings(path)
    servers = doc.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise InstallError(f'"mcpServers" in {path} is not an object; refusing to rewrite it.')
    current = servers.get(OMP_MCP_SERVER)
    if current is not None and not _is_beacon_mcp_entry(current, token_file):
        raise InstallError(
            f"{path} already has an MCP server named {OMP_MCP_SERVER!r} that this installer did "
            "not write; rename or remove it, then run the install again."
        )
    return doc, servers, current


def _json_indent(path: Path) -> str | int:
    """The file's own indentation (omp writes tabs), so the diff shows only our entry."""
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line[:1] == "\t":
                return "\t"
            if line[:1] == " ":
                return len(line) - len(line.lstrip(" "))
    return 2


def _check_writable_dir(directory: Path) -> None:
    """Raise unless ``directory`` is, or can be created as, a directory this user can write in."""
    existing = directory
    while not os.path.lexists(existing):
        existing = existing.parent
    if not existing.is_dir() or not os.access(existing, os.W_OK | os.X_OK):
        raise InstallError(
            f"{existing} is not a directory this user can write to, and omp's files go there."
        )


def omp_preflight(source_dir: Path, target_dir: Path, omp_dir: Path) -> None:
    """Everything that can make the omp part fail, checked before the install changes anything
    (the enrollment token is single use, so failing after it would cost a new one)."""
    if not (source_dir / OMP_EXTENSION_SOURCE).is_file():
        raise InstallError(
            f"{OMP_EXTENSION_SOURCE} is not available: this Beacon server is older than its omp "
            "support. Update Beacon, or install without --omp."
        )
    # The extension always runs ~/.beacon/beacon-hook.sh; installed anywhere else, omp would
    # report nothing.
    if target_dir.resolve() != DEFAULT_TARGET_DIR.resolve():
        raise InstallError(
            f"--omp needs the default --target-dir ({DEFAULT_TARGET_DIR}): omp's extension runs "
            "the hook script from there."
        )
    _omp_mcp_state(omp_dir / "mcp.json", omp_token_path(target_dir))
    _check_writable_dir(omp_dir)
    _check_writable_dir(omp_dir / "extensions")


def install_omp(source_dir: Path, target_dir: Path, omp_dir: Path, beacon_url: str) -> list[str]:
    """Install the extension and the MCP entry; the lines to print."""
    source = source_dir / OMP_EXTENSION_SOURCE
    known = target_dir / OMP_EXTENSION_SOURCE
    previous = known.read_bytes() if known.is_file() else None
    wanted = source.read_bytes()

    lines = []
    extension = omp_dir / "extensions" / OMP_EXTENSION_TARGET
    current = extension.read_bytes() if extension.is_file() else None
    if current == wanted:
        lines.append(f"omp: extension {extension} is already up to date.")
    else:
        # An earlier Beacon copy is simply replaced (that is the update path); anything else is
        # somebody's own file under our name, so it is kept next to it.
        saved = backup(extension) if current is not None and current != previous else None
        extension.parent.mkdir(parents=True, exist_ok=True)
        _replace_with_copy(source, extension, 0o644)
        lines.append(f"omp: extension installed as {extension} (copy of {known}).")
        if saved:
            lines.append(f"omp: the file that was there is kept as {saved}")
    # The copy uninstall compares with changes only now: if the line above failed, the old copy
    # still matches the extension that is installed.
    copy_into(source, known)

    token_file = omp_token_path(target_dir)
    mcp_path = omp_dir / "mcp.json"
    doc, servers, existing = _omp_mcp_state(mcp_path, token_file)
    entry = omp_mcp_entry(beacon_url, token_file)
    if existing == entry:
        lines.append(f"omp: MCP server {OMP_MCP_SERVER!r} in {mcp_path} is already up to date.")
    else:
        servers[OMP_MCP_SERVER] = entry
        saved = backup(mcp_path)
        write_json(mcp_path, doc)
        lines.append(f"omp: MCP server {OMP_MCP_SERVER!r} written to {mcp_path}, no token in it.")
        if saved:
            lines.append(f"omp: previous {mcp_path.name} saved as {saved}")
    lines.append("omp: start a new omp session to report to Beacon.")
    return lines


def write_json(path: Path, data: dict[str, Any]) -> None:
    """Write the file the way it was laid out (omp's own files use tabs), 0600 when new."""
    text = json.dumps(data, indent=_json_indent(path), ensure_ascii=False) + "\n"
    write_atomic(path, text, 0o600)


def _replace_with_copy(src: Path, dst: Path, mode: int) -> None:
    """Copy byte for byte through a temp file, so omp never loads half an extension."""
    fd, tmp_name = tempfile.mkstemp(dir=str(dst.parent), prefix=dst.name + ".", suffix=".tmp")
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        shutil.copyfile(src, tmp)
        tmp.chmod(mode)
        os.replace(tmp, dst)
    except BaseException:
        if tmp.exists():
            tmp.unlink()
        raise


def uninstall_omp(target_dir: Path, omp_dir: Path) -> list[str]:
    """Remove what `install --omp` added and can still be recognised as its own: the extension
    when it is byte for byte the copy kept in ~/.beacon, the MCP entry when it is the one written
    here. Anything edited since stays, and is said so."""
    lines = []
    extension = omp_dir / "extensions" / OMP_EXTENSION_TARGET
    known = target_dir / OMP_EXTENSION_SOURCE
    if extension.is_file():
        if known.is_file() and extension.read_bytes() == known.read_bytes():
            extension.unlink()
            lines.append(f"Removed the omp extension {extension}.")
        else:
            lines.append(
                f"Left {extension} alone: it is not the copy Beacon installed (or that copy "
                f"in {target_dir} is gone)."
            )

    mcp_path = omp_dir / "mcp.json"
    try:
        doc = read_settings(mcp_path)
    except InstallError as exc:
        return [*lines, f"Left {mcp_path} alone: {exc}"]
    servers = doc.get("mcpServers")
    current = servers.get(OMP_MCP_SERVER) if isinstance(servers, dict) else None
    if current is None:
        return lines
    if not _is_beacon_mcp_entry(current, omp_token_path(target_dir)):
        return [*lines, f"Left the MCP server {OMP_MCP_SERVER!r} in {mcp_path} alone: not ours."]
    del servers[OMP_MCP_SERVER]
    if not servers:
        del doc["mcpServers"]
    saved = backup(mcp_path)
    write_json(mcp_path, doc)
    return [*lines, f"Removed the MCP server {OMP_MCP_SERVER!r} from {mcp_path} (backup: {saved})."]


def cmd_install(args: argparse.Namespace) -> None:
    beacon_url = args.beacon_url.rstrip("/")
    target_dir = Path(args.target_dir).expanduser()
    settings_path = Path(args.settings).expanduser()
    machine = args.machine or socket.gethostname()
    source_dir = Path(__file__).resolve().parent
    omp_dir = omp_agent_dir(args.omp_dir) if args.omp else None
    if omp_dir:
        omp_preflight(source_dir, target_dir, omp_dir)

    # 0700: the token lives here, which is why settings.json never holds it.
    target_dir.mkdir(parents=True, exist_ok=True)
    target_dir.chmod(0o700)
    reporter_dst = target_dir / "beacon_reporter.py"
    hook_dst = target_dir / HOOK_SCRIPT_NAME
    copy_into(Path(__file__).resolve(), reporter_dst)
    copy_into(source_dir / HOOK_SCRIPT_NAME, hook_dst)
    # The ledger CLI and the wake-up watcher ship with the reporter; an older
    # download without them still installs the hooks.
    for name in (*LEDGER_CLI_FILES, WAKE_MODULE_FILE):
        if (source_dir / name).is_file():
            copy_into(source_dir / name, target_dir / name)

    token = enroll(beacon_url, args.enroll_token, machine)
    token_file = target_dir / "token"
    write_private(token_file, token + "\n")

    env = {
        "BEACON_URL": beacon_url,
        "BEACON_MACHINE": machine,
        "BEACON_TOKEN_FILE": str(token_file),
    }
    if os.environ.get("BEACON_TLS_ALLOW_LEGACY_CA"):
        # Needed for enrollment, so it will be needed by every hook too.
        env["BEACON_TLS_ALLOW_LEGACY_CA"] = os.environ["BEACON_TLS_ALLOW_LEGACY_CA"]
    merge_env_file(target_dir / "env", env)

    settings = read_settings(settings_path)
    saved = backup(settings_path)
    replaced = strip_beacon_entries(settings, hook_dst)  # re-install never duplicates
    skipped = add_beacon_entries(settings, hook_dst)
    write_settings(settings_path, settings)

    print(f"Installed Beacon's reporter into {target_dir} as machine {machine!r}.")
    print(
        f"Hooks: {len(HOOK_STATUS) - len(skipped)} entries in {settings_path}"
        + (f" (replacing {replaced} from a previous install)" if replaced else "")
    )
    if skipped:
        print(f"  Skipped (existing value is not a list): {', '.join(skipped)}")
    if saved:
        print(f"Previous settings saved as {saved}")
    if omp_dir:
        for line in install_omp(source_dir, target_dir, omp_dir, beacon_url):
            print(line)
    verify(beacon_url, token, machine)
    print("New Claude Code sessions will report to Beacon.")
    if (target_dir / "beacon-log.sh").is_file():
        print(f"Agent ledger CLI: {target_dir / 'beacon-log.sh'} (alias it as beacon-log)")
    print(f"To undo: python3 {reporter_dst} uninstall")


def cmd_uninstall(args: argparse.Namespace) -> None:
    target_dir = Path(args.target_dir).expanduser()
    settings_path = Path(args.settings).expanduser()
    settings = read_settings(settings_path)
    removed = strip_beacon_entries(settings, target_dir / HOOK_SCRIPT_NAME)
    if removed:
        saved = backup(settings_path)
        write_settings(settings_path, settings)
        print(f"Removed {removed} Beacon hook entries from {settings_path} (backup: {saved}).")
    else:
        print(f"No Beacon hook entries in {settings_path}; nothing changed.")
    # omp is opt-in, so this finds nothing on a machine that never used it. A profile or a
    # directory other than the default is found the way install found it (--omp-dir, the
    # environment). A problem there never stops the rest of the uninstall.
    try:
        omp_lines = uninstall_omp(target_dir, omp_agent_dir(args.omp_dir))
    except InstallError as exc:
        omp_lines = [f"omp was not checked: {exc}"]
    for line in omp_lines:
        print(line)
    # The wake-up watcher leaves by itself once its directory is gone; waited for here so that
    # nothing of Beacon runs after an uninstall. beacon_wake.py goes too: a session that is
    # already running keeps calling its hooks, and without the module they remember nothing and
    # start no watcher (`install` brings it back).
    wake = wake_module()
    if wake is not None:
        removed_run_dir = wake.stop(WAKE_RUN_DIR)
    else:  # no watcher can run without beacon_wake.py; only its files may be left
        removed_run_dir = WAKE_RUN_DIR.exists()
        shutil.rmtree(WAKE_RUN_DIR, ignore_errors=True)
    if removed_run_dir:
        print(f"Stopped waking idle sessions and removed {WAKE_RUN_DIR}.")
    wake_file = target_dir / WAKE_MODULE_FILE
    if wake_file.is_file():
        wake_file.unlink()
        print(f"Removed {wake_file}.")
    print(f"{target_dir} was left in place; delete it to remove the credential too.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Beacon reporter for Claude Code hooks")
    parser.add_argument("--beacon-url", default=BEACON_URL)
    sub = parser.add_subparsers(dest="command", required=True)

    report = sub.add_parser("report", help="report one hook event read from stdin")
    # No `choices=`: argparse would exit 2 on an unknown hook type, and exit 2
    # from a hook tells Claude Code to block the tool call.
    report.add_argument("--hook-type", required=True)
    report.set_defaults(func=cmd_report)

    install = sub.add_parser("install", help="install and wire into Claude Code")
    install.add_argument("--beacon-url", required=True)
    install.add_argument("--enroll-token", required=True, help="from the panel's Machines page")
    install.add_argument("--machine", help="name to report as (default: hostname)")
    install.add_argument("--settings", default=str(DEFAULT_SETTINGS))
    install.add_argument("--target-dir", default=str(DEFAULT_TARGET_DIR))
    install.add_argument(
        "--omp",
        action="store_true",
        help="also set up omp (oh-my-pi): its extension and Beacon's MCP server",
    )
    install.add_argument(
        "--omp-dir",
        help="omp's agent directory (default: omp's own rule, ~/.omp/agent; honours "
        "PI_CODING_AGENT_DIR and OMP_PROFILE)",
    )
    install.set_defaults(func=cmd_install)

    uninstall = sub.add_parser("uninstall", help="remove Beacon's hook entries")
    uninstall.add_argument("--settings", default=str(DEFAULT_SETTINGS))
    uninstall.add_argument("--target-dir", default=str(DEFAULT_TARGET_DIR))
    uninstall.add_argument("--omp-dir", help="omp's agent directory, if not the default one")
    uninstall.set_defaults(func=cmd_uninstall)

    headers = sub.add_parser(
        "mcp-headers", help="print the auth header for Beacon's MCP server (headersHelper)"
    )
    headers.set_defaults(func=cmd_mcp_headers)

    waiting = sub.add_parser(
        "waiting",
        help="print the ids of the operator's replies waiting for the session named on stdin",
    )
    waiting.set_defaults(func=cmd_waiting)

    # Not for people: `report` starts it, detached, when a session goes idle.
    watch = sub.add_parser("wake-watch", help=argparse.SUPPRESS)
    watch.set_defaults(func=cmd_wake_watch)

    try:
        args = parser.parse_args()
    except SystemExit:
        # Parsing failed (or --help). If this looks like a hook run, exit 0:
        # exit 2 from a hook tells Claude Code to block the tool call.
        if "waiting" in sys.argv[1:]:
            print_waiting([])  # the extension always expects its one line
            sys.exit(0)
        if "report" in sys.argv[1:] or "wake-watch" in sys.argv[1:]:
            sys.exit(0)
        raise

    try:
        args.func(args)
    except InstallError as exc:
        print(f"{args.command} failed: {exc}", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        if args.command in ("report", "waiting", "wake-watch"):
            return  # Beacon down, network error, anything: never fail the hook
        print(f"{args.command} failed: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
