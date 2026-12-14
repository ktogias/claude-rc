"""The config file: its schema, validation, and the Project each [[project]] entry describes.

Everything here is pure except `load_config`, which reads the file. The config decides which
commands run as the user, so, like ~/.ssh/config, it is refused when another user could change it.
"""

from __future__ import annotations

import grp
import hashlib
import json
import os
import pwd
import re
import stat
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from claude_rc import paths
from claude_rc.errors import ConfigError

SPAWN_MODES = ("same-dir", "worktree", "session")
PERMISSION_MODES = ("acceptEdits", "auto", "bypassPermissions", "default", "dontAsk", "plan")
NAME_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
ENV_NAME_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

Check = Callable[[object], str | None]


def _is_bool(value: object) -> str | None:
    return None if isinstance(value, bool) else "must be true or false"


def _is_str(value: object) -> str | None:
    return None if isinstance(value, str) else "must be a string"


def _is_path(value: object) -> str | None:
    if isinstance(value, str) and paths.is_config_path(value) and "\0" not in value:
        return None
    return "must be an absolute path or start with ~"


def _is_optional_path(value: object) -> str | None:
    return None if value == "" else _is_path(value)


def _is_positive_int(value: object) -> str | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return "must be a whole number of at least 1"
    return None


def _is_str_list(value: object) -> str | None:
    ok = isinstance(value, list) and all(isinstance(item, str) and "\0" not in item for item in value)
    return None if ok else "must be a list of strings"


def _is_env_table(value: object) -> str | None:
    if not isinstance(value, dict):
        return 'must be a table of NAME = "value"'
    for key, item in value.items():
        if not ENV_NAME_PATTERN.fullmatch(key):
            return f"has {key!r}, which is not a valid variable name"
        if not isinstance(item, str) or "\0" in item:
            return f"{key} must be a string"
    return None


def _one_of(*choices: str) -> Check:
    def check(value: object) -> str | None:
        if value in choices:
            return None
        return "must be one of " + ", ".join(choice or '""' for choice in choices)

    return check


@dataclass(frozen=True)
class Option:
    """A key allowed in [defaults] and in every [[project]]."""

    default: object
    check: Check


# The single source of option names, defaults and validation. Project has one field per entry.
OPTIONS: Mapping[str, Option] = {
    "enabled": Option(True, _is_bool),
    "spawn": Option("same-dir", _one_of(*SPAWN_MODES)),
    "capacity": Option(32, _is_positive_int),
    # Claude Code needs the startup session to preserve the environment across restarts.
    "create_session_in_dir": Option(True, _is_bool),
    "permission_mode": Option("", _one_of("", *PERMISSION_MODES)),
    "name_prefix": Option("", _is_str),
    "settings": Option("", _is_optional_path),
    "extra_args": Option([], _is_str_list),
    "login_shell": Option(True, _is_bool),
    "env": Option({}, _is_env_table),
    "claude": Option("", _is_optional_path),
}
# Keys that only make sense on a single [[project]].
PROJECT_KEYS: Mapping[str, Check] = {"dir": _is_path, "name": _is_str}


@dataclass(frozen=True)
class Project:
    """One [[project]] entry with [defaults] applied: one Remote Control server for one folder."""

    name: str
    dir: str
    enabled: bool
    spawn: str
    capacity: int
    create_session_in_dir: bool
    permission_mode: str
    name_prefix: str
    settings: str
    extra_args: tuple[str, ...]
    login_shell: bool
    env: Mapping[str, str]
    claude: str

    def real_dir(self) -> str:
        """The folder with symlinks resolved: how processes running in it report their cwd."""
        return os.path.realpath(self.dir)

    @property
    def claude_config_dir(self) -> str | None:
        """The CLAUDE_CONFIG_DIR this project's server uses, if its env sets one."""
        return self.env.get("CLAUDE_CONFIG_DIR")

    def server_args(self) -> list[str]:
        """The arguments after the claude binary: `remote-control --spawn ... `."""
        args = ["remote-control", "--spawn", self.spawn]
        if self.spawn != "session":  # a single-session server takes neither flag
            args += ["--capacity", str(self.capacity)]
            args.append("--create-session-in-dir" if self.create_session_in_dir else "--no-create-session-in-dir")
        if self.permission_mode:
            args += ["--permission-mode", self.permission_mode]
        if self.name_prefix:
            args += ["--remote-control-session-name-prefix", self.name_prefix]
        if self.settings:
            args += ["--settings", paths.expand(self.settings)]
        return [*args, *self.extra_args]

    def fingerprint(self) -> str:
        """Identifies everything a running server was started with; a change needs a restart."""
        started_with = {
            "args": self.server_args(),
            "dir": self.dir,
            "env": dict(self.env),
            "login_shell": self.login_shell,
            "claude": self.claude,
        }
        return hashlib.sha256(json.dumps(started_with, sort_keys=True).encode()).hexdigest()[:16]


@dataclass(frozen=True)
class Config:
    source: str
    projects: tuple[Project, ...]

    def get(self, name: str) -> Project | None:
        return next((project for project in self.projects if project.name == name), None)

    def require(self, name: str) -> Project:
        project = self.get(name)
        if project is None:
            raise ConfigError(f"no project named {name!r} in {self.source}")
        return project

    @property
    def enabled_names(self) -> set[str]:
        return {project.name for project in self.projects if project.enabled}


def _validate(where: str, table: Mapping[str, object], checks: Mapping[str, Check]) -> None:
    unknown = sorted(set(table) - set(checks))
    if unknown:
        allowed = ", ".join(sorted(checks))
        raise ConfigError(f"{where}: unknown key(s) {', '.join(unknown)} (allowed: {allowed})")
    for key, value in table.items():
        problem = checks[key](value)
        if problem:
            raise ConfigError(f"{where}: {key} {problem}")


def _build_project(where: str, raw: Mapping[str, Any], defaults: Mapping[str, Any]) -> Project:
    _validate(where, raw, {**{key: option.check for key, option in OPTIONS.items()}, **PROJECT_KEYS})
    if "dir" not in raw:
        raise ConfigError(f"{where}: dir is required")
    directory = paths.expand(raw["dir"])
    name = raw.get("name") or os.path.basename(directory)
    if not NAME_PATTERN.fullmatch(name):
        raise ConfigError(
            f"{where}: name {name!r} may only hold letters, digits, '.', '_' and '-' (set name = \"...\" to choose one)"
        )
    options: dict[str, Any] = {key: option.default for key, option in OPTIONS.items()}
    options.update(defaults)
    options.update({key: value for key, value in raw.items() if key in OPTIONS})
    options["env"] = {**defaults.get("env", {}), **raw.get("env", {})}
    options["extra_args"] = tuple(options["extra_args"])
    return Project(name=name, dir=directory, **options)


def parse_config(text: str, source: str = "config") -> Config:
    """Parse and validate config text. Raises ConfigError naming the entry and key at fault."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{source}: {error}") from None
    unknown = sorted(set(data) - {"defaults", "project"})
    if unknown:
        raise ConfigError(f"{source}: unknown top-level key(s) {', '.join(unknown)} (use [defaults] and [[project]])")
    defaults = data.get("defaults", {})
    raw_projects = data.get("project", [])
    if not isinstance(defaults, dict) or not isinstance(raw_projects, list):
        raise ConfigError(f"{source}: write [defaults] as a table and each project as [[project]]")
    _validate(f"{source} [defaults]", defaults, {key: option.check for key, option in OPTIONS.items()})

    projects: list[Project] = []
    for index, raw in enumerate(raw_projects, 1):
        where = f"{source} [[project]] #{index}"
        if not isinstance(raw, dict):
            raise ConfigError(f"{where}: write each project as a [[project]] table")
        project = _build_project(where, raw, defaults)
        _check_unique(where, project, projects)
        projects.append(project)
    return Config(source=source, projects=tuple(projects))


def _check_unique(where: str, project: Project, earlier: list[Project]) -> None:
    for other in earlier:
        if other.name == project.name:
            raise ConfigError(f"{where}: name {project.name!r} is already used by {other.dir}; set a different name")
        if other.real_dir() == project.real_dir():
            raise ConfigError(f"{where}: {project.dir} is already listed as {other.name!r}")


def _is_private_group(gid: int) -> bool:
    """A group only the current user can be in: their user-private group, as on Debian and Fedora."""
    try:
        user = pwd.getpwuid(os.getuid())
        group = grp.getgrgid(gid)
    except KeyError:
        return False
    return gid == user.pw_gid and group.gr_name == user.pw_name and set(group.gr_mem) <= {user.pw_name}


def ensure_private(path: Path) -> None:
    """Refuse a file, or its folder, that a user other than the owner could change.

    Like OpenSSH, group write is fine when the group is the user's private group (umask 002 setups).
    """
    for target in (path, path.parent):
        info = target.stat()
        if info.st_uid != os.getuid():
            raise ConfigError(f"{target} belongs to another user; claude-rc only runs a config you own")
        group_writable = bool(info.st_mode & stat.S_IWGRP) and not _is_private_group(info.st_gid)
        if group_writable or info.st_mode & stat.S_IWOTH:
            raise ConfigError(f"{target} can be changed by other users; fix it with: chmod go-w {target}")


def load_config(path: Path | None = None) -> Config:
    path = path or paths.config_path()
    if not path.exists():
        raise ConfigError(f"no config at {path}; run `claude-rc install` to create one")
    ensure_private(path)
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as error:
        raise ConfigError(f"{path} is not UTF-8 text: {error}") from None
    return parse_config(text, str(path))
