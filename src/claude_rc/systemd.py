"""The systemd user manager and its journal.

Use cases depend on the `Systemd` protocol; `UserSystemd` implements it with `systemctl --user` and
`journalctl --user`, and tests substitute a fake. Servers are named by project name throughout; the
mapping to unit names (`claude-rc@<name>.service`) stays in this module.
"""

from __future__ import annotations

import re
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from claude_rc import paths
from claude_rc.errors import ClaudeRcError

TEMPLATE = "claude-rc@.service"
TARGET = "claude-rc.target"
_PREFIX, _SUFFIX = "claude-rc@", ".service"
_UP_STATES = ("active", "activating", "reloading")

Runner = Callable[..., "subprocess.CompletedProcess[str]"]
Clock = Callable[[], tuple[float, float]]  # (unix time, CLOCK_MONOTONIC) now


def unit_for(name: str) -> str:
    return f"{_PREFIX}{name}{_SUFFIX}"


def name_of(unit: str) -> str | None:
    """The project name in a `claude-rc@<name>.service` unit name, if it is one."""
    if unit.startswith(_PREFIX) and unit.endswith(_SUFFIX) and len(unit) > len(_PREFIX) + len(_SUFFIX):
        return unit[len(_PREFIX) : -len(_SUFFIX)]
    return None


@dataclass(frozen=True)
class UnitInfo:
    name: str
    active: str = "inactive"  # ActiveState
    sub: str = "dead"  # SubState
    pid: int = 0  # MainPID: the server itself once the launcher has exec'd it
    boot: str = ""  # UnitFileState: "enabled" means it starts with claude-rc.target
    started_at: float | None = None  # unix time the current process started
    restarts: int = 0
    invocation: str = ""

    @property
    def is_up(self) -> bool:
        """Running, or on its way up: starting it again would do nothing."""
        return self.active in _UP_STATES

    @property
    def is_restarting(self) -> bool:
        """Waiting out the restart delay after the server exited."""
        return self.active == "activating" and self.sub == "auto-restart"

    @property
    def is_enabled(self) -> bool:
        return self.boot == "enabled"


class Systemd(Protocol):
    def info(self, name: str) -> UnitInfo: ...
    def instances(self) -> set[str]: ...
    def enable(self, *names: str) -> None: ...
    def disable(self, *names: str) -> None: ...
    def start(self, *names: str) -> None: ...
    def stop(self, *names: str) -> None: ...
    def restart(self, *names: str) -> None: ...
    def journal(self, info: UnitInfo, lines: int = 400) -> list[str]: ...


def _parse_properties(output: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in output.splitlines() if "=" in line)


def _wall_clock(monotonic_usec: int, clock: Clock) -> float | None:
    """Turn a CLOCK_MONOTONIC timestamp in microseconds (0 = never) into unix time.

    Monotonic timestamps read the same on every systemd version, unlike the formatted ones
    (`--timestamp=unix` needs systemd 251).
    """
    if monotonic_usec <= 0:
        return None
    now_wall, now_monotonic = clock()
    return now_wall - (now_monotonic - monotonic_usec / 1_000_000)


def _clock() -> tuple[float, float]:
    return time.time(), time.clock_gettime(time.CLOCK_MONOTONIC)


def _as_int(value: str | None) -> int:
    try:
        return int(value or 0)
    except ValueError:
        return 0


class UserSystemd:
    """`systemctl --user` and `journalctl --user`."""

    _PROPERTIES = (
        "ActiveState",
        "SubState",
        "MainPID",
        "UnitFileState",
        "NRestarts",
        "ExecMainStartTimestampMonotonic",
        "InvocationID",
    )

    def __init__(self, run: Runner = subprocess.run, unit_dir: Path | None = None, clock: Clock = _clock) -> None:
        self._run = run
        self._clock = clock
        self.unit_dir = unit_dir or paths.unit_dir()

    def systemctl(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        result = self._run(["systemctl", "--user", *args], capture_output=True, text=True, check=False)
        if check and result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise ClaudeRcError(f"systemctl --user {' '.join(args)} failed: {detail}")
        return result

    def _units(self, names: Sequence[str]) -> list[str]:
        return [unit_for(name) for name in names]

    def info(self, name: str) -> UnitInfo:
        props = [f"--property={prop}" for prop in self._PROPERTIES]
        # A unit systemd has never heard of still answers with defaults; a failure here means
        # systemctl itself is broken, and guessing "stopped" would let --force checks pass.
        values = _parse_properties(self.systemctl("show", unit_for(name), *props).stdout)
        return UnitInfo(
            name=name,
            active=values.get("ActiveState") or "inactive",
            sub=values.get("SubState") or "dead",
            pid=_as_int(values.get("MainPID")),
            boot=values.get("UnitFileState", ""),
            started_at=_wall_clock(_as_int(values.get("ExecMainStartTimestampMonotonic")), self._clock),
            restarts=_as_int(values.get("NRestarts")),
            invocation=values.get("InvocationID", ""),
        )

    def instances(self) -> set[str]:
        """Servers systemd knows about: loaded instances, and instances enabled under the target."""
        listed = self.systemctl("list-units", f"{_PREFIX}*{_SUFFIX}", "--all", "--plain", "--no-legend", check=False)
        units = {line.split()[0] for line in listed.stdout.splitlines() if line.strip()}
        wants = self.unit_dir / f"{TARGET}.wants"
        if wants.is_dir():
            units |= {link.name for link in wants.iterdir()}
        return {name for unit in units if (name := name_of(unit))}

    def enable(self, *names: str) -> None:
        self.systemctl("enable", *self._units(names))

    def disable(self, *names: str) -> None:
        """Stop and stop starting at boot."""
        self.systemctl("disable", "--now", *self._units(names))

    def start(self, *names: str) -> None:
        self.systemctl("start", *self._units(names))

    def stop(self, *names: str) -> None:
        self.systemctl("stop", *self._units(names))

    def restart(self, *names: str) -> None:
        self.systemctl("restart", *self._units(names))

    def journal(self, info: UnitInfo, lines: int = 400) -> list[str]:
        """Output of the unit's current run (its invocation), oldest first, without blank lines."""
        if not info.invocation:
            return []
        result = self._run(
            [
                "journalctl",
                "--user",
                f"_SYSTEMD_INVOCATION_ID={info.invocation}",
                "--output=cat",
                "--no-pager",
                "--quiet",
                f"--lines={lines}",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        return [line for line in result.stdout.splitlines() if line.strip()]

    # Administration of the units themselves (install, uninstall, doctor).

    def daemon_reload(self) -> None:
        self.systemctl("daemon-reload")

    def enable_target(self) -> None:
        self.systemctl("enable", TARGET)

    def disable_target(self) -> None:
        self.systemctl("disable", "--now", TARGET, check=False)

    def target_state(self) -> str:
        return self.systemctl("is-enabled", TARGET, check=False).stdout.strip() or "unknown"

    def version(self) -> int | None:
        """The systemd version number, e.g. 257."""
        match = re.match(r"systemd (\d+)", self.systemctl("--version", check=False).stdout)
        return int(match.group(1)) if match else None

    def environment(self) -> dict[str, str]:
        return _parse_properties(self.systemctl("show-environment", check=False).stdout)


def journal_command(name: str, lines: int, follow: bool) -> list[str]:
    """The journalctl command line that shows a server's log to a person."""
    command = ["journalctl", "--user", f"--unit={unit_for(name)}", f"--lines={lines}", "--no-pager"]
    return [*command, "--follow"] if follow else command
