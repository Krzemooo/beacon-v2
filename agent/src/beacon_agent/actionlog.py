"""The agent's own record of what it was asked to do and what it did.

Two files in the agent directory, both mode 0600:

* ``actions.jsonl``: append-only, one JSON object per line: every action
  received (before it runs), every refusal, every result. Rotated to
  ``actions.jsonl.1`` at 10 MB. Beacon cannot edit it: it is the machine's
  own account, for when the server's audit log is in doubt.
* ``results.json``: the results of the last 1,000 action ids. An id seen
  again (Beacon re-sends unfinished actions after a reconnect) gets the
  stored result back instead of running twice. An id that was received but
  has no result (the agent died mid-action) is answered with an error,
  never run again: doing something twice is worse than reporting a gap.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections import OrderedDict
from pathlib import Path
from typing import Any

from beacon_agent.protocol import iso, utcnow

MAX_LOG_BYTES = 10 * 1024 * 1024
KEEP_RESULTS = 1000
# Marks an id that was received but has no result yet.
PENDING = "pending"


def write_private(path: Path, text: str) -> None:
    """Write ``text`` atomically (temp file, then rename), mode 0600, in a
    directory only the user may read (if this creates it)."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class ActionLog:
    def __init__(self, log_path: Path, results_path: Path, *, max_bytes: int = MAX_LOG_BYTES):
        self.log_path = log_path
        self.results_path = results_path
        self.max_bytes = max_bytes
        # An OrderedDict remembers insertion order, so the oldest id is the
        # first one: trimming to KEEP_RESULTS drops from the front.
        self._results: OrderedDict[str, Any] = OrderedDict()
        self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(self.results_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, list) and len(item) == 2 and isinstance(item[0], str):
                    self._results[item[0]] = item[1]

    def _save(self) -> None:
        while len(self._results) > KEEP_RESULTS:
            self._results.popitem(last=False)
        write_private(self.results_path, json.dumps([[k, v] for k, v in self._results.items()]))

    def append(self, event: str, **fields: Any) -> None:
        """One line in actions.jsonl."""
        record = {"at": iso(utcnow()), "event": event, **fields}
        line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
        self.log_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._rotate_if_needed()
        # O_APPEND: every write goes to the end, even with two writers.
        # The mode applies only when the file is created.
        fd = os.open(self.log_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(line)

    def _rotate_if_needed(self) -> None:
        try:
            size = self.log_path.stat().st_size
        except FileNotFoundError:
            return
        if size >= self.max_bytes:
            os.replace(self.log_path, self.log_path.with_name(self.log_path.name + ".1"))

    # --- idempotency -------------------------------------------------------------

    def seen(self, action_id: str) -> bool:
        return action_id in self._results

    def stored(self, action_id: str) -> dict[str, Any] | None:
        """The stored action_result data, or None (unknown or still pending)."""
        value = self._results.get(action_id)
        return value if isinstance(value, dict) else None

    def is_pending(self, action_id: str) -> bool:
        return self._results.get(action_id) == PENDING

    def begin(self, action_id: str, kind: str, params: dict[str, Any]) -> None:
        """Record the action **before** it runs."""
        self.append("received", action_id=action_id, kind=kind, params=params)
        self._results[action_id] = PENDING
        self._save()

    def finish(self, action_id: str, result: dict[str, Any]) -> None:
        self._results[action_id] = result
        self._results.move_to_end(action_id)
        self._save()
        self.append("result", action_id=action_id, ok=result.get("ok"), data=result)

    def refuse(self, action_id: str | None, reason: str, result: dict[str, Any] | None) -> None:
        """An action refused before it could run (bad params, unknown kind,
        expired). Logged even when the frame was too broken to answer."""
        self.append("refused", action_id=action_id, reason=reason)
        if action_id is not None and result is not None:
            self._results[action_id] = result
            self._save()
