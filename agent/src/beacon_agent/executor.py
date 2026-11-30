"""The executor the agent runs with: the four actions, wired to this
machine's config and its registry of managed sessions.

Capabilities are found out once, at start: ``claude --version`` and
``claude --help`` (does this claude have ``--session-id``, and
``--permission-prompts``?). A claude without ``--session-id`` cannot run
headless sessions Beacon can link, so the capability is dropped with a
clear reason rather than failing later (PLAN-009 "Claude Code flag drift").
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from beacon_agent import procs
from beacon_agent.actions import guards
from beacon_agent.actions.base import ActionFailed, Executor
from beacon_agent.actions.headless import Headless
from beacon_agent.actions.listing import list_sessions_handler
from beacon_agent.actions.tmux import Tmux
from beacon_agent.config import Config
from beacon_agent.protocol import Action, SendInput, StartSession, StopSession
from beacon_agent.registry import Managed, Registry

log = logging.getLogger(__name__)

VERSION = re.compile(r"\d+\.\d+[\w.\-]*")


class SessionExecutor(Executor):
    def __init__(self, config: Config) -> None:
        super().__init__()
        self.config = config
        self.registry = Registry(config.state_file)
        # Held from "is there room for one more session" until the new one
        # is registered, so concurrent starts cannot exceed max_concurrent.
        self.launching = asyncio.Lock()
        self.caps: dict[str, Any] = {"headless": False, "interactive": False, "resume": False}
        # Why there is no headless capability, when there is none.
        self.claude_problem: str | None = None
        self.headless = Headless(config, self.registry, self)
        self.tmux = Tmux(config, self.registry, self)
        self.handlers["list_sessions"] = list_sessions_handler(self.registry)
        self.handlers["start_session"] = self._start
        self.handlers["send_input"] = self._send
        self.handlers["stop_session"] = self._stop

    # --- capabilities ----------------------------------------------------------------

    async def detect(self) -> None:
        caps: dict[str, Any] = {"headless": False, "interactive": False, "resume": False}
        try:
            claude = guards.claude_executable(self.config.claude_path)
        except ActionFailed as exc:
            self.claude_problem = exc.message
            claude = None
        if claude is not None:
            version = await procs.run_capture([claude, "--version"])
            helptext = await procs.run_capture([claude, "--help"])
            if version is None or helptext is None:
                self.claude_problem = f"{claude} does not answer --version/--help"
            else:
                found = VERSION.search(version[1])
                caps["claude"] = found.group(0) if found else version[1].strip()[:50]
                if "--session-id" in helptext[1]:
                    caps["headless"] = caps["resume"] = True
                    self.claude_problem = None
                else:
                    self.claude_problem = f"{claude} has no --session-id; update Claude Code"
                caps["permission_prompts"] = "--permission-prompts" in helptext[1]
        if self.claude_problem:
            log.warning("no headless sessions: %s", self.claude_problem)
        # Interactive sessions need tmux 3+, so never on Windows (PLAN-009
        # open question 1: unsupported there in v2.0).
        tmux_version = None if procs.IS_WINDOWS else await self.tmux.version()
        if tmux_version is not None:
            caps["tmux"] = tmux_version
        caps["interactive"] = bool(tmux_version and caps["headless"])
        self.caps = caps

    def capabilities(self) -> dict[str, Any]:
        return dict(self.caps)

    def orphan_on_restart(self) -> bool:
        return procs.breakaway_refused

    # --- lifecycle --------------------------------------------------------------------

    async def start(self) -> None:
        await self.detect()
        await self.headless.adopt()
        await self.tmux.adopt()

    async def close(self) -> None:
        await self.headless.close()
        await self.tmux.close()

    def managed(self) -> list[dict[str, Any]]:
        return [m.public() for m in self.registry.running()]

    def running(self) -> int:
        return len(self.registry.running())

    # --- the actions ------------------------------------------------------------------

    def _managed(self, session_id: str) -> Managed:
        managed = self.registry.get(session_id)
        if managed is None:
            # Never a session a human started: only the agent's own.
            raise ActionFailed("not_managed", f"{session_id} was not started by this agent")
        return managed

    async def _start(self, action: Action) -> dict[str, Any]:
        params = action.params
        assert isinstance(params, StartSession)
        if params.mode == "headless":
            return await self.headless.start(params)
        return await self.tmux.start(params)

    async def _send(self, action: Action) -> dict[str, Any]:
        params = action.params
        assert isinstance(params, SendInput)
        managed = self._managed(params.session_id)
        if managed.mode == "headless":
            return await self.headless.send(managed, params)
        return await self.tmux.send(managed, params)

    async def _stop(self, action: Action) -> dict[str, Any]:
        params = action.params
        assert isinstance(params, StopSession)
        managed = self._managed(params.session_id)
        if managed.mode == "headless":
            return await self.headless.stop(managed, params)
        return await self.tmux.stop(managed, params)


def build_executor(config: Config) -> Executor:
    return SessionExecutor(config)
