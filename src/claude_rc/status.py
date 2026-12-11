"""`claude-rc status`: what each server is doing, gathered from systemd, the journal and /proc."""

from __future__ import annotations

import os
import re
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from claude_rc.claude import TrustStore
from claude_rc.config import Config, Project
from claude_rc.errors import ClaudeRcError
from claude_rc.paths import tilde
from claude_rc.procs import ProcessTable
from claude_rc.state import StateStore
from claude_rc.systemd import Systemd, UnitInfo

ENVIRONMENT_PATTERN = re.compile(r"Environment ID: (env_\w+)")
LAUNCHER_PREFIX = "claude-rc:"


@dataclass(frozen=True)
class ServerStatus:
    name: str
    project: Project | None
    unit: UnitInfo
    sessions: int
    environment: str | None  # the claude.ai environment the server registered, once it has
    waiting_for: tuple[int, ...]
    last_line: str
    notes: tuple[str, ...]

    @property
    def state(self) -> str:
        if self.unit.is_restarting:
            return "restarting"
        if self.unit.active != "active":
            return {"inactive": "stopped"}.get(self.unit.active, self.unit.active)
        if self.waiting_for:
            return "waiting"
        return "running" if self.environment else "starting"


@dataclass(frozen=True)
class ForeignServer:
    """A `claude remote-control` started outside claude-rc in a configured folder."""

    name: str
    pid: int
    sessions: int

    def describe(self) -> str:
        return (
            f"{self.name}: a `claude remote-control` started outside claude-rc serves this folder (pid {self.pid},"
            f" {self.sessions} session(s)); claude-rc's server waits until it exits"
        )


@dataclass(frozen=True)
class StatusReport:
    servers: tuple[ServerStatus, ...]
    foreign: tuple[ForeignServer, ...] = ()


def environment_id(log: Sequence[str]) -> str | None:
    for line in reversed(log):
        match = ENVIRONMENT_PATTERN.search(line)
        if match:
            return match.group(1)
    return None


def _problem_line(log: Sequence[str]) -> str | None:
    """The line that best explains why a running server has not registered.

    That is its last error, else its last line of its own (the launcher's lines are skipped).
    """
    own = [line for line in log if not line.startswith(LAUNCHER_PREFIX)]
    errors = [line for line in own if line.startswith("Error")]
    candidates = errors or own
    return candidates[-1] if candidates else None


def _config_notes(project: Project | None, trust: TrustStore) -> list[str]:
    if project is None:
        return ["not in the config: `claude-rc sync` stops it"]
    notes = [] if project.enabled else ["enabled = false in the config: `claude-rc sync` stops it"]
    if not os.path.isdir(project.dir):
        notes.append(f"folder {project.dir} is missing")
    elif trust.is_trusted(project.dir, project.claude_config_dir) is False:
        notes.append(f"no workspace trust recorded: run `claude` in {tilde(project.dir)} once")
    return notes


def _runtime_notes(server: ServerStatus, log: Sequence[str], fingerprint: str | None) -> list[str]:
    name, unit = server.name, server.unit
    if unit.is_restarting:
        return [f"exited; restarts automatically (see `claude-rc logs {name}`)"]
    if unit.active == "failed":
        return [f"failed (see `claude-rc logs {name}`); `claude-rc start {name}` tries again"]
    notes = []
    if server.project and fingerprint and fingerprint != server.project.fingerprint():
        notes.append(f"config changed since it started: `claude-rc restart {name}` applies it")
    if unit.active == "active" and not server.environment and not server.waiting_for:
        problem = _problem_line(log)
        if problem:
            notes.append(f"not serving yet: {problem}")
    return notes


def server_status(
    name: str, project: Project | None, *, systemd: Systemd, procs: ProcessTable, states: StateStore, trust: TrustStore
) -> ServerStatus:
    unit = systemd.info(name)
    run = states.current(name, unit.pid)
    log = systemd.journal(unit) if unit.is_up else []
    server = ServerStatus(
        name=name,
        project=project,
        unit=unit,
        sessions=procs.sessions_of(unit.pid),
        environment=environment_id(log),
        waiting_for=run.waiting_for if run else (),
        last_line=log[-1] if log else "",
        notes=(),
    )
    notes = _config_notes(project, trust) + _runtime_notes(server, log, run.fingerprint if run else None)
    return replace(server, notes=tuple(notes))


def foreign_servers(config: Config, procs: ProcessTable, managed: Iterable[int]) -> list[ForeignServer]:
    by_dir = {project.real_dir(): project.name for project in config.projects}
    skip = set(managed)
    found = []
    for proc in procs.servers():
        name = by_dir.get(procs.cwd(proc.pid) or "")
        if name and proc.pid not in skip:
            found.append(ForeignServer(name=name, pid=proc.pid, sessions=procs.sessions_of(proc.pid)))
    return found


def collect(
    config: Config,
    *,
    systemd: Systemd,
    procs: ProcessTable,
    states: StateStore,
    trust: TrustStore,
    names: Sequence[str] = (),
) -> StatusReport:
    """Status of every configured server, then of servers systemd still runs that the config dropped."""
    wanted = [project.name for project in config.projects]
    wanted += sorted(systemd.instances() - set(wanted))
    if names:
        unknown = [name for name in names if name not in wanted]
        if unknown:
            raise ClaudeRcError(f"unknown project(s): {', '.join(unknown)} (see `claude-rc list`)")
        wanted = [name for name in wanted if name in names]
    servers = tuple(
        server_status(name, config.get(name), systemd=systemd, procs=procs, states=states, trust=trust)
        for name in wanted
    )
    foreign = foreign_servers(config, procs, (server.unit.pid for server in servers if server.unit.pid))
    if names:
        foreign = [server for server in foreign if server.name in names]
    return StatusReport(servers=servers, foreign=tuple(foreign))


def format_duration(seconds: float) -> str:
    total = int(max(0, seconds))
    days, rest = divmod(total, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days}d{hours:02d}h"
    if hours:
        return f"{hours}h{minutes:02d}m"
    if minutes:
        return f"{minutes}m{secs:02d}s"
    return f"{secs}s"


def _row(server: ServerStatus, now: float) -> list[str]:
    unit = server.unit
    up = format_duration(now - unit.started_at) if unit.pid and unit.started_at else "-"
    return [
        server.name,
        server.state,
        unit.boot or "-",
        str(unit.pid or "-"),
        up,
        str(server.sessions) if unit.pid else "-",
        server.environment or "-",
        tilde(server.project.dir) if server.project else "-",
    ]


def render(report: StatusReport, verbose: bool = False, now: float | None = None) -> str:
    if not report.servers:
        return "no servers configured: `claude-rc add DIR` adds one"
    now = time.time() if now is None else now
    header = ["NAME", "STATE", "BOOT", "PID", "UP", "SESSIONS", "ENVIRONMENT", "DIR"]
    rows = [header] + [_row(server, now) for server in report.servers]
    widths = [max(len(row[i]) for row in rows) for i in range(len(header))]
    lines = ["  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip() for row in rows]
    notes = [f"{server.name}: {note}" for server in report.servers for note in server.notes]
    notes += [server.describe() for server in report.foreign]
    if verbose:
        notes += [f"{server.name}: last log line: {server.last_line}" for server in report.servers if server.last_line]
    if notes:
        lines += ["", *(f"* {note}" for note in notes)]
    return "\n".join(lines)
