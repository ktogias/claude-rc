"""Installing and removing the systemd units, and creating the first config.

The units ship as package data. The template's ExecStart is filled in at install time with the
Python interpreter claude-rc is installed in, so the service runs exactly this installation however
it was installed (uv tool, pipx, pip, a virtualenv).
"""

from __future__ import annotations

import os
import pwd
import subprocess
import sys
from importlib import resources
from pathlib import Path

from claude_rc import paths
from claude_rc.config_edit import write_atomic
from claude_rc.errors import ClaudeRcError
from claude_rc.systemd import TARGET, TEMPLATE, UserSystemd

EXEC_START_PLACEHOLDER = "@EXEC_START@"


def data_text(name: str) -> str:
    """A file shipped in the package's data folder."""
    return resources.files("claude_rc").joinpath("data", name).read_text(encoding="utf-8")


def systemd_quote(argument: str) -> str:
    """Write one argument for a unit's ExecStart= line."""
    if any(char in argument for char in "\"'\\") or not argument.isprintable():
        raise ClaudeRcError(
            f"systemd cannot run a program from {argument!r}: it holds a quote, backslash or control character"
        )
    escaped = argument.replace("%", "%%").replace("$", "$$")  # systemd specifiers and variables
    return f'"{escaped}"' if any(char.isspace() for char in escaped) else escaped


def exec_start(python: str | None = None) -> str:
    # -P: never put the working directory on sys.path, so a stray `claude_rc` folder can't shadow us.
    return f"{systemd_quote(python or sys.executable)} -P -m claude_rc exec %i"


def rendered_units(python: str | None = None) -> dict[str, str]:
    template = data_text(f"{TEMPLATE}.in").replace(EXEC_START_PLACEHOLDER, exec_start(python))
    return {TEMPLATE: template, TARGET: data_text(TARGET)}


def outdated_units(unit_dir: Path, python: str | None = None) -> list[str]:
    """Units that are missing from unit_dir or differ from what this installation would write."""
    wanted = rendered_units(python)
    return [
        unit
        for unit, text in wanted.items()
        if not (unit_dir / unit).exists() or (unit_dir / unit).read_text(encoding="utf-8") != text
    ]


def install_units(systemd: UserSystemd) -> list[Path]:
    """Write the units that changed, reload systemd, and enable the target. Returns the files written."""
    systemd.unit_dir.mkdir(parents=True, exist_ok=True)
    units = rendered_units()
    written = []
    for unit in outdated_units(systemd.unit_dir):
        target = systemd.unit_dir / unit
        target.write_text(units[unit], encoding="utf-8")
        written.append(target)
    if written:
        systemd.daemon_reload()
    systemd.enable_target()
    return written


def remove_units(systemd: UserSystemd) -> list[Path]:
    systemd.disable_target()
    removed = []
    for unit in (TEMPLATE, TARGET):
        target = systemd.unit_dir / unit
        if target.exists():
            target.unlink()
            removed.append(target)
    systemd.systemctl("daemon-reload", check=False)
    return removed


def create_config(path: Path | None = None) -> Path | None:
    """Write the annotated example config if there is none yet. Returns its path if it was created."""
    path = path or paths.config_path()
    if path.exists():
        return None
    write_atomic(path, data_text("config.example.toml"))
    return path


def current_user() -> str:
    return os.environ.get("USER") or pwd.getpwuid(os.getuid()).pw_name


def linger_enabled(user: str | None = None) -> bool | None:
    """Whether the user's services start at boot without a login. None if loginctl can't tell."""
    try:
        result = subprocess.run(
            ["loginctl", "show-user", user or current_user(), "--property=Linger", "--value"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    value = result.stdout.strip()
    return {"yes": True, "no": False}.get(value)
