"""The sessions this agent started ("managed" sessions), kept in
``~/.beacon/agent/state.json`` so they survive an agent restart.

Only sessions the agent started itself are here. ``send_input`` and
``stop_session`` refuse every other id (``not_managed``): the agent never
reaches into a session a human started (PLAN-009 open question 2).
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from beacon_agent.actionlog import write_private
from beacon_agent.protocol import iso, utcnow

log = logging.getLogger(__name__)

# Finished sessions are kept this long in the list, so a resume can find
# them; older ones are dropped.
KEEP_EXITED = 200


@dataclass
class Managed:
    session_id: str
    mode: Literal["headless", "interactive"]
    cwd: str
    state: Literal["running", "exited"] = "running"
    pid: int | None = None
    # The tmux session name (interactive only).
    tmux_target: str | None = None
    started_at: str = field(default_factory=lambda: iso(utcnow()))
    exited_at: str | None = None
    exit_code: int | None = None
    # How many runs this session has had (1 + resumes).
    runs: int = 1
    # What it was started with; a resume runs with the same.
    permission_mode: str = "default"
    allowed_tools: list[str] = field(default_factory=list)
    model: str | None = None
    name: str | None = None

    def public(self) -> dict[str, Any]:
        """What ``hello`` and ``list_sessions`` report."""
        data: dict[str, Any] = {
            "session_id": self.session_id,
            "mode": self.mode,
            "state": self.state,
            "cwd": self.cwd,
            "started_at": self.started_at,
        }
        if self.pid is not None:
            data["pid"] = self.pid
        return data


class Registry:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.sessions: dict[str, Managed] = {}
        self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for item in raw.get("sessions", []) if isinstance(raw, dict) else []:
            try:
                managed = Managed(**item)
            except TypeError:
                log.warning("ignoring an unreadable entry in %s", self.path)
                continue
            self.sessions[managed.session_id] = managed

    def save(self) -> None:
        exited = [m for m in self.sessions.values() if m.state == "exited"]
        for old in sorted(exited, key=lambda m: m.exited_at or "")[:-KEEP_EXITED]:
            del self.sessions[old.session_id]
        data = {"sessions": [asdict(m) for m in self.sessions.values()]}
        write_private(self.path, json.dumps(data, indent=1))

    def add(self, managed: Managed) -> None:
        self.sessions[managed.session_id] = managed
        self.save()

    def get(self, session_id: str) -> Managed | None:
        return self.sessions.get(session_id)

    def running(self) -> list[Managed]:
        return [m for m in self.sessions.values() if m.state == "running"]

    def mark_exited(self, session_id: str, exit_code: int | None) -> None:
        managed = self.sessions.get(session_id)
        if managed is None:
            return
        managed.state = "exited"
        managed.exit_code = exit_code
        managed.exited_at = iso(utcnow())
        managed.pid = None
        self.save()

    def listing(self) -> list[dict[str, Any]]:
        newest = sorted(self.sessions.values(), key=lambda m: m.started_at, reverse=True)
        return [m.public() for m in newest[:100]]
