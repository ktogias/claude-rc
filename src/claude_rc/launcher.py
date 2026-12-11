"""`claude-rc exec NAME`: what claude-rc@NAME.service runs. It ends by becoming `claude remote-control`.

1. Load the config and find the project. A config problem exits with 78, which the unit does not
   restart (RestartPreventExitStatus=78); any other failure exits with 1 and is retried.
2. Re-enter through the user's login shell once, so the server and its sessions get the same PATH
   and variables as in a terminal.
3. Check the folder, and drop variables that would break Remote Control.
4. While a server started outside claude-rc serves the folder, wait: Claude Code refuses a second
   one. Afterwards start over, so a config change made meanwhile is picked up.
5. Record what the server starts with, then exec claude in the folder. The pid stays the same, so
   systemd's main process is the server itself.
"""

from __future__ import annotations

import os
import pwd
import shlex
import shutil
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import NoReturn, TextIO

from claude_rc.claude import TrustStore, find_claude, git_root
from claude_rc.config import Project, load_config
from claude_rc.errors import ConfigError
from claude_rc.procs import ProcessTable
from claude_rc.state import RunState, StateStore

EX_FAILURE = 1
EX_CONFIG = 78
WAIT_POLL_SECONDS = 10
REENTRY_MARK = "CLAUDE_RC_SHELL"
# An API key makes Remote Control refuse to start; CLAUDECODE marks a process as running inside
# another Claude session.
DROPPED_ENV = ("ANTHROPIC_API_KEY", "CLAUDECODE", REENTRY_MARK)
LOGIN_SHELLS = ("bash", "zsh", "ksh", "sh", "dash")


@dataclass(frozen=True)
class LaunchPlan:
    argv: list[str]
    cwd: str
    env: dict[str, str]
    warnings: list[str]


def self_command(name: str) -> list[str]:
    """The command that runs the launcher again, with the same interpreter."""
    return [sys.executable, "-P", "-m", "claude_rc", "exec", name]


def login_shell(user_shell: str) -> str:
    """The user's shell if it takes `-l -c` like sh does, else bash."""
    if os.path.basename(user_shell) in LOGIN_SHELLS and os.path.isabs(user_shell):
        return user_shell
    return shutil.which("bash") or "/bin/bash"


def reentry_command(name: str, shell: str) -> list[str]:
    # The command reaches the shell as positional parameters, never as code to parse.
    return [shell, "-lc", 'exec "$0" "$@"', *self_command(name)]


def plan_launch(project: Project, environ: Mapping[str, str], claude: str, trust: TrustStore) -> LaunchPlan:
    """The exact command, folder and environment of the server. Raises ConfigError if it can't run."""
    if not os.path.isdir(project.dir):
        raise ConfigError(f"directory {project.dir} does not exist")
    if project.spawn == "worktree" and not git_root(project.dir):
        raise ConfigError(f'spawn = "worktree" needs a git repository, and {project.dir} is not one')
    warnings = []
    if trust.is_trusted(project.dir, project.claude_config_dir) is False:
        warnings.append(
            f"Claude Code has no workspace trust recorded for {project.dir}; if the server stops on that,"
            " run `claude` there once and accept the trust prompt"
        )
    if environ.get("ANTHROPIC_API_KEY"):
        warnings.append("ignoring ANTHROPIC_API_KEY: Remote Control needs a claude.ai login")
    env = {key: value for key, value in environ.items() if key not in DROPPED_ENV}
    env.update(project.env)
    env["PWD"] = project.dir
    return LaunchPlan(argv=[claude, *project.server_args()], cwd=project.dir, env=env, warnings=warnings)


def _user_shell() -> str:
    return pwd.getpwuid(os.getuid()).pw_shell


@dataclass
class Runtime:
    """The side effects the launcher has; tests replace them."""

    execve: Callable[[str, list[str], Mapping[str, str]], NoReturn] = os.execve
    execvpe: Callable[[str, list[str], Mapping[str, str]], NoReturn] = os.execvpe
    chdir: Callable[[str], None] = os.chdir
    sleep: Callable[[float], None] = time.sleep
    processes: Callable[[], ProcessTable] = ProcessTable.snapshot
    states: StateStore = field(default_factory=StateStore)
    trust: TrustStore = field(default_factory=TrustStore)
    user_shell: Callable[[], str] = _user_shell
    pid: Callable[[], int] = os.getpid
    out: TextIO = field(default_factory=lambda: sys.stdout)
    err: TextIO = field(default_factory=lambda: sys.stderr)


class _Log:
    def __init__(self, name: str, runtime: Runtime) -> None:
        self._prefix = f"claude-rc: {name}: "
        self._runtime = runtime

    def note(self, message: str) -> None:
        print(self._prefix + message, file=self._runtime.out, flush=True)

    def problem(self, message: str) -> None:
        print(self._prefix + message, file=self._runtime.err, flush=True)


def _wait_for_other_servers(project: Project, runtime: Runtime, log: _Log) -> bool:
    """Block while a server outside claude-rc serves the folder. True if there was one."""
    me = runtime.pid()
    others = runtime.processes().servers_in(project.real_dir(), exclude={me})
    if not others:
        return False
    pids = ", ".join(map(str, others))
    log.note(
        f"{project.dir} is already served by `claude remote-control` outside claude-rc (pid {pids});"
        " waiting for it to exit"
    )
    runtime.states.write(project.name, RunState(pid=me, waiting_for=tuple(others)))
    while others:
        runtime.sleep(WAIT_POLL_SECONDS)
        others = runtime.processes().servers_in(project.real_dir(), exclude={me})
    log.note("the other server is gone; starting")
    return True


def _enabled_project(name: str, config_path: Path | None) -> Project:
    project = load_config(config_path).require(name)
    if not project.enabled:
        raise ConfigError(f"{name} has enabled = false in the config")
    return project


def run(
    name: str, environ: Mapping[str, str] | None = None, runtime: Runtime | None = None, config_path: Path | None = None
) -> int:
    """Become the Remote Control server for project `name`. Returns only on failure."""
    runtime = runtime or Runtime()
    env = dict(os.environ if environ is None else environ)
    log = _Log(name, runtime)
    try:
        project = _enabled_project(name, config_path)
        if project.login_shell and env.get(REENTRY_MARK) != "1":
            shell = login_shell(runtime.user_shell())
            runtime.execve(shell, reentry_command(name, shell), {**env, REENTRY_MARK: "1"})
        plan = plan_launch(project, env, find_claude(project.claude), runtime.trust)
        for warning in plan.warnings:
            log.problem(warning)
        if _wait_for_other_servers(project, runtime, log):
            runtime.execve(sys.executable, self_command(name), env)
        runtime.states.write(name, RunState(pid=runtime.pid(), fingerprint=project.fingerprint()))
        log.note(f"serving {project.dir}: {shlex.join(plan.argv)}")
        runtime.chdir(plan.cwd)
        runtime.execvpe(plan.argv[0], plan.argv, plan.env)
    except (ConfigError, ValueError) as error:  # ValueError: an environment execve refuses
        log.problem(str(error))
        return EX_CONFIG
    except OSError as error:  # e.g. claude missing halfway through an update: worth retrying
        log.problem(f"cannot start: {error}")
    return EX_FAILURE
