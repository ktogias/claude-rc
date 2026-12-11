"""What each running server was started with, kept in the user's runtime directory.

The launcher writes a record before it becomes `claude remote-control` (same pid), so `status` and
`sync` can tell whether a server still matches the config. The runtime directory is a per-user tmpfs,
so records disappear with the processes at reboot.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from claude_rc import paths


@dataclass(frozen=True)
class RunState:
    pid: int
    fingerprint: str | None = None  # set once the server runs; see Project.fingerprint
    waiting_for: tuple[int, ...] = ()  # pids of servers outside claude-rc it waits on


class StateStore:
    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory or paths.runtime_dir()

    def _file(self, name: str) -> Path:
        return self.directory / f"{name}.json"

    def write(self, name: str, state: RunState) -> None:
        record = {"pid": state.pid, "fingerprint": state.fingerprint, "waiting_for": list(state.waiting_for)}
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._file(name).write_text(json.dumps(record), encoding="utf-8")
        except OSError:
            pass  # informational only: a server runs fine without its record

    def read(self, name: str) -> RunState | None:
        try:
            record = json.loads(self._file(name).read_text(encoding="utf-8"))
            return RunState(
                pid=int(record["pid"]),
                fingerprint=record.get("fingerprint"),
                waiting_for=tuple(int(pid) for pid in record.get("waiting_for", ())),
            )
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def current(self, name: str, pid: int) -> RunState | None:
        """The record of the process with this pid; None if the record belongs to an earlier one."""
        state = self.read(name)
        return state if state and pid and state.pid == pid else None

    def remove(self, name: str) -> None:
        self._file(name).unlink(missing_ok=True)
