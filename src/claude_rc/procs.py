"""A snapshot of the user's processes, read from /proc, to find Remote Control servers and sessions.

A server is a process whose command line is `claude ... remote-control ...`; the sessions it runs are
its children started with `--sdk-url`. Both are heuristics over Claude Code's command lines.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

SESSION_FLAG = "--sdk-url"


@dataclass(frozen=True)
class Proc:
    pid: int
    ppid: int
    uid: int
    args: tuple[str, ...]

    @property
    def is_server(self) -> bool:
        """A `claude remote-control` server (not one of the sessions it spawns)."""
        return "remote-control" in self.args[1:3] and SESSION_FLAG not in self.args

    @property
    def is_session(self) -> bool:
        return SESSION_FLAG in self.args


def _read_proc(root: Path, pid: int) -> Proc | None:
    base = root / str(pid)
    try:
        uid = base.stat().st_uid
        stat_line = (base / "stat").read_text(encoding="utf-8", errors="replace")
        raw_args = (base / "cmdline").read_bytes()
        # The command name in /proc/<pid>/stat is in parentheses and may contain spaces.
        ppid = int(stat_line.rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return None  # gone meanwhile, or not readable
    args = tuple(arg.decode(errors="replace") for arg in raw_args.split(b"\0") if arg)
    return Proc(pid=pid, ppid=ppid, uid=uid, args=args)


class ProcessTable:
    def __init__(self, procs: Iterable[Proc], root: Path = Path("/proc")) -> None:
        self.procs = list(procs)
        self._root = root

    @classmethod
    def snapshot(cls, root: Path = Path("/proc")) -> ProcessTable:
        pids = (int(entry.name) for entry in os.scandir(root) if entry.name.isdigit())
        return cls((proc for pid in pids if (proc := _read_proc(root, pid))), root)

    def cwd(self, pid: int) -> str | None:
        try:
            return os.readlink(self._root / str(pid) / "cwd")
        except OSError:
            return None

    def sessions_of(self, pid: int) -> int:
        """How many sessions the server with this pid is running."""
        return sum(1 for proc in self.procs if proc.ppid == pid and proc.is_session) if pid else 0

    def servers(self, uid: int | None = None) -> list[Proc]:
        """Remote Control servers, by default only the current user's."""
        owner = os.getuid() if uid is None else uid
        return [proc for proc in self.procs if proc.uid == owner and proc.is_server]

    def servers_in(self, directory: str, exclude: Iterable[int] = (), uid: int | None = None) -> list[int]:
        """Pids of the user's servers whose working directory is `directory`."""
        skip = set(exclude)
        return [proc.pid for proc in self.servers(uid) if proc.pid not in skip and self.cwd(proc.pid) == directory]
