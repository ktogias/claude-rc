"""What claude-rc needs to know about Claude Code: its binary, login, and workspace trust."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from claude_rc import paths


def find_claude(configured: str = "") -> str:
    """The claude binary: the configured path, else the first on PATH or in the native install's folder."""
    if configured:
        return paths.expand(configured)
    search = os.pathsep.join([os.environ.get("PATH", ""), str(paths.home() / ".local" / "bin")])
    return shutil.which("claude", path=search) or "claude"


def git_root(directory: str) -> str | None:
    """The top folder of the git repository holding `directory`, or None outside git."""
    try:
        result = subprocess.run(
            ["git", "-C", directory, "rev-parse", "--show-toplevel"],  # noqa: S607 - git from PATH is intended
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


class TrustStore:
    """Workspace trust as Claude Code records it in .claude.json, read once per file.

    Claude Code matches folders by their real path, and a folder is trusted when it or any folder
    above it is (trusting a folder in a git repository records the repository's top folder). A
    project whose env sets CLAUDE_CONFIG_DIR uses that account's .claude.json.
    """

    def __init__(self, path: Path | None = None) -> None:
        self._default_path = path
        self._cache: dict[Path, dict[str, Any] | None] = {}

    def _projects(self, config_dir: str | None) -> dict[str, Any] | None:
        path = paths.claude_json_path(config_dir) if config_dir else (self._default_path or paths.claude_json_path())
        if path not in self._cache:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                projects = data.get("projects") if isinstance(data, dict) else None
                self._cache[path] = projects if isinstance(projects, dict) else {}
            except (OSError, ValueError):
                self._cache[path] = None
        return self._cache[path]

    def is_trusted(self, directory: str, config_dir: str | None = None) -> bool | None:
        """True or False as recorded; None when Claude Code's state file cannot be read."""
        projects = self._projects(config_dir)
        if projects is None:
            return None
        real = Path(os.path.realpath(directory))
        for candidate in (real, *real.parents):
            entry = projects.get(str(candidate))
            if isinstance(entry, dict) and entry.get("hasTrustDialogAccepted"):
                return True
        return False


def auth_status(claude: str, config_dir: str | None = None) -> dict[str, Any] | None:
    """`claude auth status --json` (for another CLAUDE_CONFIG_DIR if given), or None if unreadable."""
    env = {**os.environ, "CLAUDE_CONFIG_DIR": config_dir} if config_dir else None
    try:
        result = subprocess.run(
            [claude, "auth", "status", "--json"], capture_output=True, text=True, timeout=30, check=False, env=env
        )
        data = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return data if isinstance(data, dict) else None


def version(claude: str) -> str | None:
    try:
        result = subprocess.run([claude, "--version"], capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None
