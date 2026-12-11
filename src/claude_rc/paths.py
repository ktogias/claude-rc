"""Where claude-rc and Claude Code keep their files.

Every location is read from the environment when it is asked for, so tests and unusual setups can
move it with the usual variables (XDG_CONFIG_HOME, XDG_RUNTIME_DIR, CLAUDE_CONFIG_DIR,
CLAUDE_RC_CONFIG).

Paths in the config are absolute or start with `~`. Nothing else is expanded: a relative path or a
`$VARIABLE` would mean different folders to the service (which runs in the home folder with the
login shell's environment) and to the CLI (which runs wherever you are).
"""

from __future__ import annotations

import os
from pathlib import Path


def home() -> Path:
    return Path.home()


def config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or home() / ".config")


def config_path() -> Path:
    """The claude-rc config file."""
    return Path(os.environ.get("CLAUDE_RC_CONFIG") or config_home() / "claude-rc" / "config.toml")


def unit_dir() -> Path:
    """Where systemd looks for the user's own units."""
    return config_home() / "systemd" / "user"


def runtime_dir() -> Path:
    """Per-boot state of running servers (a tmpfs that only the user can read)."""
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(base) / "claude-rc"


def claude_json_path(config_dir: str | None = None) -> Path:
    """Claude Code's own state file, which records workspace trust per folder.

    `config_dir` is a CLAUDE_CONFIG_DIR to use instead of the current environment's.
    """
    claude_dir = config_dir or os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(claude_dir) / ".claude.json" if claude_dir else home() / ".claude.json"


def is_config_path(path: str) -> bool:
    """Whether a path is written the way the config allows: absolute, or starting with `~`."""
    return path.startswith(("/", "~"))


def expand(path: str) -> str:
    """Absolute form of a config path: `~` expanded, normalised, no trailing `/`."""
    return os.path.abspath(os.path.expanduser(path))


def tilde(path: str) -> str:
    """Display form of an absolute path: the home directory written as `~`."""
    root = str(home())
    if path == root or path.startswith(root + os.sep):
        return "~" + path[len(root) :]
    return path
