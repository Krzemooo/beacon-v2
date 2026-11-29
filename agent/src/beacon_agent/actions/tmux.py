"""Interactive sessions: Claude Code in a detached tmux session (macOS and
Linux), so a human can ``tmux attach -t beacon-<id>`` and take over.

* start: ``tmux new-session -d -s beacon-<first 8 of id> -c <cwd> --
  <claude> --session-id <id> --permission-mode M``. Several arguments
  after ``--`` are executed directly by tmux, without a shell.
* input: refused (``busy``) while Claude Code shows a dialog, since the
  Enter would answer it; refused for a session that has ended or whose tmux
  session is not the one this agent started. The text goes into a tmux paste buffer **on stdin**
  (``load-buffer -``), then ``paste-buffer -p`` (bracketed paste, so a
  newline inside the text does not submit early) and, to submit,
  ``send-keys Enter``. Nothing is ever typed through ``send-keys`` text,
  and nothing passes through a shell.
* stop: Escape (so no open permission dialog takes the Enter), paste
  ``/exit`` and Enter, then ``kill-session`` after the grace period.

Only sessions this agent started (managed) are ever touched. Every tmux
call is bounded and never raises, like the reporter's ``tmux_capture``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import subprocess
import uuid
from typing import TYPE_CHECKING, Any

from beacon_agent import procs
from beacon_agent.actions import guards
from beacon_agent.actions.base import ActionFailed
from beacon_agent.config import Config
from beacon_agent.protocol import SendInput, StartSession, StopSession
from beacon_agent.registry import Managed, Registry

if TYPE_CHECKING:
    from beacon_agent.executor import SessionExecutor

log = logging.getLogger(__name__)

TMUX_TIMEOUT_S = 5.0
WATCH_EVERY_S = 2.0
TMUX_VERSION = re.compile(r"(\d+)\.(\d+)")
# Claude Code's dialogs (permission and trust prompts) list numbered choices
# with "1. Yes" first, and the Enter that submits typed text would answer
# them. Its input box never shows such a line.
DIALOG = re.compile(r"^\s*(?:[❯>]\s*)?1\.\s+Yes\b")
# How many lines at the bottom of the pane are searched for one.
DIALOG_LINES = 15
# A tmux user option on the session: which Beacon session it runs, so a
# different tmux session that later got the same name is never typed into.
OWNER_OPTION = "@beacon_session"


def session_name(session_id: str) -> str:
    return "beacon-" + session_id[:8]


def tmux_literal(text: str) -> str:
    """``text`` as tmux reads it literally where it expands formats (the
    ``-c`` directory): ``#`` starts a format there, ``##`` is a plain ``#``."""
    return text.replace("#", "##")


class Tmux:
    def __init__(self, config: Config, registry: Registry, executor: SessionExecutor) -> None:
        self.config = config
        self.registry = registry
        self.executor = executor
        self._watcher: asyncio.Task[None] | None = None

    def _base(self) -> list[str]:
        if self.config.tmux_path is None:
            raise ActionFailed("tmux_missing", "tmux_path is not configured on this machine")
        base = [str(self.config.tmux_path)]
        if self.config.tmux_socket:
            base += ["-L", self.config.tmux_socket]
        return base

    async def tmux(self, *args: str, stdin: str | None = None) -> tuple[int, str]:
        """Run one tmux command; (exit code, output). Never raises for tmux
        itself failing: -1 when it could not run or timed out."""
        argv = self._base() + list(args)
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
        except OSError as exc:
            return -1, str(exc)
        try:
            # communicate(input=...) writes stdin, closes it, and reads all
            # output, without the deadlock of doing those by hand.
            out, _ = await asyncio.wait_for(
                proc.communicate(stdin.encode("utf-8") if stdin is not None else None),
                TMUX_TIMEOUT_S,
            )
        except TimeoutError:
            await procs.kill_and_reap(proc)
            return -1, "tmux timed out"
        return proc.returncode or 0, out.decode("utf-8", "replace")

    async def version(self) -> str | None:
        """tmux's version if it is 3.0 or newer (direct exec of a command
        given as several arguments), else None."""
        if self.config.tmux_path is None:
            return None
        code, out = await self.tmux("-V")
        found = TMUX_VERSION.search(out) if code == 0 else None
        if found is None or int(found.group(1)) < 3:
            return None
        return out.strip().removeprefix("tmux ").strip()[:50]

    async def alive(self, name: str) -> bool:
        code, _ = await self.tmux("has-session", "-t", f"={name}")
        return code == 0

    async def dialog_open(self, name: str) -> bool:
        """Is Claude Code showing a dialog? True too when the pane cannot be
        read: nothing is typed blind."""
        code, out = await self.tmux("capture-pane", "-p", "-t", f"={name}:")
        if code != 0:
            return True
        lines = [line for line in out.splitlines() if line.strip()][-DIALOG_LINES:]
        return any(DIALOG.match(line) for line in lines)

    async def owns(self, name: str, session_id: str) -> bool:
        """Is tmux session ``name`` alive and the one started for ``session_id``?"""
        code, out = await self.tmux("show-options", "-v", "-t", f"={name}:", OWNER_OPTION)
        return code == 0 and out.strip() == session_id

    async def paste(self, name: str, text: str, *, submit: bool) -> None:
        buffer = f"{name}-in"
        code, out = await self.tmux("load-buffer", "-b", buffer, "-", stdin=text)
        if code != 0:
            raise ActionFailed("internal", f"tmux load-buffer failed: {out.strip()[:200]}")
        code, out = await self.tmux("paste-buffer", "-p", "-d", "-b", buffer, "-t", f"={name}:")
        if code != 0:
            raise ActionFailed("internal", f"tmux paste-buffer failed: {out.strip()[:200]}")
        if submit:
            await self.tmux("send-keys", "-t", f"={name}:", "Enter")

    async def _wait_ready(self, name: str) -> None:
        """Until the pane shows something (Claude Code drew its screen),
        at most ``interactive_ready_s``."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.config.interactive_ready_s
        while loop.time() < deadline:
            code, out = await self.tmux("capture-pane", "-p", "-t", f"={name}:")
            if code == 0 and out.strip():
                return
            await asyncio.sleep(0.2)

    async def start(self, params: StartSession) -> dict[str, Any]:
        if not self.executor.caps.get("interactive"):
            raise ActionFailed("unsupported", "interactive sessions are not available here")
        cwd = guards.allowed_cwd(params.cwd, self.config.allowed_roots)
        guards.tools_permitted(params.allowed_tools, self.config.allowed_tools)
        claude = guards.claude_executable(self.config.claude_path)
        session_id = str(uuid.uuid4())
        name = session_name(session_id)
        command = [claude, "--session-id", session_id, "--permission-mode", params.permission_mode]
        if params.model:
            command += ["--model", params.model]
        if params.allowed_tools:
            command += ["--allowedTools", *params.allowed_tools]
        # Checking the limit and counting the new session are one step (see
        # SessionExecutor.launching); the prompt is pasted after, unlocked.
        async with self.executor.launching:
            guards.capacity(self.executor.running(), self.config.max_concurrent)
            code, out = await self.tmux(
                "new-session", "-d", "-s", name, "-c", tmux_literal(str(cwd)),
                "-x", "200", "-y", "50", "--", *command,
            )  # fmt: skip
            if code != 0:
                raise ActionFailed("spawn_failed", f"tmux new-session failed: {out.strip()[:200]}")
            await self.tmux("set-option", "-t", f"={name}:", OWNER_OPTION, session_id)
            managed = Managed(
                session_id=session_id,
                mode="interactive",
                cwd=str(cwd),
                tmux_target=name,
                permission_mode=params.permission_mode,
                allowed_tools=list(params.allowed_tools),
                model=params.model,
                name=params.name,
            )
            self.registry.add(managed)
        self._ensure_watcher()
        result: dict[str, Any] = {
            "session_id": session_id,
            "mode": "interactive",
            "tmux_session": name,
        }
        if params.prompt is not None:
            await self._wait_ready(name)
            # A dialog at start (trusting the folder, say) is the user's to
            # answer: the prompt is not typed into it.
            result["prompt_sent"] = not await self.dialog_open(name)
            if result["prompt_sent"]:
                await self.paste(name, params.prompt, submit=True)
        return result

    async def send(self, managed: Managed, params: SendInput) -> dict[str, Any]:
        name = managed.tmux_target or session_name(managed.session_id)
        if managed.state == "exited":
            raise ActionFailed("not_found", f"session {managed.session_id} has ended")
        if not await self.owns(name, managed.session_id):
            await self._report(managed)
            raise ActionFailed("not_found", f"tmux session {name} is gone")
        if await self.dialog_open(name):
            raise ActionFailed(
                "busy", "the session is showing a dialog; answer it in the terminal first"
            )
        await self.paste(name, params.text, submit=params.submit)
        return {"session_id": managed.session_id, "mode": "interactive", "submitted": params.submit}

    async def stop(self, managed: Managed, params: StopSession) -> dict[str, Any]:
        name = managed.tmux_target or session_name(managed.session_id)
        if managed.state == "exited" or not await self.owns(name, managed.session_id):
            await self._report(managed)
            return {"session_id": managed.session_id, "already_exited": True}
        # Escape first: if Claude Code is showing a permission dialog, the
        # Enter that submits /exit would otherwise answer it, and "yes" is
        # its default. Escape declines it and leaves the input box.
        await self.tmux("send-keys", "-t", f"={name}:", "Escape")
        with contextlib.suppress(ActionFailed):
            await self.paste(name, "/exit", submit=True)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + params.grace_s
        while loop.time() < deadline and await self.alive(name):  # noqa: ASYNC110
            await asyncio.sleep(0.2)
        killed = False
        if await self.alive(name):
            await self.tmux("kill-session", "-t", f"={name}")
            killed = True
        await self._report(managed)
        return {"session_id": managed.session_id, "killed": killed}

    # --- noticing sessions that end on their own --------------------------------------

    async def _report(self, managed: Managed) -> None:
        if managed.state == "exited":
            return
        self.registry.mark_exited(managed.session_id, None)
        if self.executor.emit is not None:
            await self.executor.emit(
                "session_exited", {"session_id": managed.session_id, "exit_code": None}
            )

    def _ensure_watcher(self) -> None:
        if self._watcher is None or self._watcher.done():
            self._watcher = asyncio.create_task(self._watch())

    async def _watch(self) -> None:
        while True:
            running = [m for m in self.registry.running() if m.mode == "interactive"]
            if not running:
                return
            for managed in running:
                if not await self.alive(managed.tmux_target or session_name(managed.session_id)):
                    await self._report(managed)
            await asyncio.sleep(WATCH_EVERY_S)

    async def adopt(self) -> None:
        if any(m.mode == "interactive" for m in self.registry.running()):
            self._ensure_watcher()

    async def close(self) -> None:
        if self._watcher is not None:
            self._watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._watcher
