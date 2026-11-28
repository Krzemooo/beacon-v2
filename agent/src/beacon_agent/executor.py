"""The executor the agent runs with: the four actions, wired to this
machine's config and its registry of managed sessions."""

from __future__ import annotations

from typing import Any

from beacon_agent.actions.base import Executor
from beacon_agent.actions.listing import list_sessions_handler
from beacon_agent.config import Config
from beacon_agent.registry import Registry


class SessionExecutor(Executor):
    def __init__(self, config: Config) -> None:
        super().__init__()
        self.config = config
        self.registry = Registry(config.state_file)
        self.handlers["list_sessions"] = list_sessions_handler(self.registry)

    def managed(self) -> list[dict[str, Any]]:
        return [m.public() for m in self.registry.running()]

    def running(self) -> int:
        return len(self.registry.running())


def build_executor(config: Config) -> Executor:
    return SessionExecutor(config)
