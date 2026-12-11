"""Shared fixtures: an isolated home, a fake systemd, a fake /proc and project builders."""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from claude_rc.config import OPTIONS, Project
from claude_rc.procs import ProcessTable
from claude_rc.systemd import TEMPLATE, UnitInfo


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A private home directory with every location claude-rc uses pointing inside it."""
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.delenv("CLAUDE_RC_CONFIG", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    return home


def make_project(name: str = "demo", directory: str = "/srv/demo", **overrides: Any) -> Project:
    options: dict[str, Any] = {key: option.default for key, option in OPTIONS.items()}
    options["extra_args"] = tuple(options["extra_args"])
    options.update(overrides)
    return Project(name=name, dir=directory, **options)


def write_config(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return path


@dataclass
class FakeSystemd:
    """In-memory stand-in for UserSystemd that records every change."""

    unit_dir: Path
    units: dict[str, UnitInfo] = field(default_factory=dict)
    logs: dict[str, list[str]] = field(default_factory=dict)
    calls: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    target: str = "enabled"
    systemd_version: int | None = 257
    next_pid: int = 5000

    def install(self) -> None:
        self.unit_dir.mkdir(parents=True, exist_ok=True)
        (self.unit_dir / TEMPLATE).write_text("unit", encoding="utf-8")

    def put(self, name: str, **fields: Any) -> UnitInfo:
        unit = replace(self.units.get(name, UnitInfo(name)), **fields)
        self.units[name] = unit
        return unit

    def info(self, name: str) -> UnitInfo:
        return self.units.get(name, UnitInfo(name))

    def instances(self) -> set[str]:
        return {name for name, unit in self.units.items() if unit.is_enabled or unit.is_up}

    def _record(self, verb: str, names: tuple[str, ...]) -> None:
        self.calls.append((verb, names))

    def enable(self, *names: str) -> None:
        self._record("enable", names)
        for name in names:
            self.put(name, boot="enabled")

    def disable(self, *names: str) -> None:
        self._record("disable", names)
        for name in names:
            self.put(name, boot="disabled", active="inactive", sub="dead", pid=0)

    def start(self, *names: str) -> None:
        self._record("start", names)
        for name in names:
            self.next_pid += 1
            self.put(name, active="active", sub="running", pid=self.next_pid, invocation=f"inv-{name}")

    def stop(self, *names: str) -> None:
        self._record("stop", names)
        for name in names:
            self.put(name, active="inactive", sub="dead", pid=0)

    def restart(self, *names: str) -> None:
        self._record("restart", names)
        self.start(*names)

    def journal(self, info: UnitInfo, lines: int = 400) -> list[str]:
        return self.logs.get(info.name, [])[-lines:]

    def daemon_reload(self) -> None:
        self._record("daemon-reload", ())

    def enable_target(self) -> None:
        self._record("enable-target", ())

    def disable_target(self) -> None:
        self._record("disable-target", ())

    def target_state(self) -> str:
        return self.target

    def environment(self) -> dict[str, str]:
        return self.env

    def version(self) -> int | None:
        return self.systemd_version

    def systemctl(self, *args: str, check: bool = True) -> None:
        self._record("systemctl", args)


@pytest.fixture
def systemd(tmp_path: Path) -> FakeSystemd:
    return FakeSystemd(unit_dir=tmp_path / "units")


@dataclass
class FakeProc:
    """Builds a /proc-like tree that ProcessTable.snapshot can read."""

    root: Path

    def add(self, pid: int, args: list[str], ppid: int = 1, cwd: Path | str | None = None) -> None:
        base = self.root / str(pid)
        base.mkdir(parents=True)
        (base / "stat").write_text(f"{pid} (proc name) S {ppid} 0 0", encoding="utf-8")
        (base / "cmdline").write_bytes(b"\0".join(arg.encode() for arg in args) + b"\0")
        if cwd is not None:
            os.symlink(str(cwd), base / "cwd")

    def table(self) -> ProcessTable:
        return ProcessTable.snapshot(self.root)


@pytest.fixture
def procfs(tmp_path: Path) -> FakeProc:
    root = tmp_path / "proc"
    root.mkdir()
    return FakeProc(root)
