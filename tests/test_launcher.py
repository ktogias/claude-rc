from __future__ import annotations

import io
import subprocess
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

import pytest

from claude_rc import launcher
from claude_rc.claude import TrustStore
from claude_rc.errors import ConfigError
from claude_rc.launcher import EX_CONFIG, EX_FAILURE, REENTRY_MARK, Runtime, plan_launch, run
from claude_rc.procs import ProcessTable
from claude_rc.state import RunState, StateStore
from tests.conftest import make_project, write_config


class Exec(Exception):  # noqa: N818 - raised instead of replacing the test process
    def __init__(self, path: str, argv: list[str], env: Mapping[str, str]) -> None:
        super().__init__(path)
        self.path, self.argv, self.env = path, argv, dict(env)


def fake_exec(path: str, argv: list[str], env: Mapping[str, str]) -> NoReturn:
    raise Exec(path, argv, env)


class Trust(TrustStore):
    def __init__(self, trusted: bool | None = True) -> None:
        super().__init__(Path("/nonexistent"))
        self.trusted = trusted

    def is_trusted(self, directory: str, config_dir: str | None = None) -> bool | None:
        return self.trusted


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "work"
    directory.mkdir()
    return directory


class Servers(ProcessTable):
    """Answers servers_in from a script: one list of other servers' pids per poll."""

    def __init__(self, polls: list[list[int]]) -> None:
        super().__init__([])
        self.polls = polls
        self.asked: list[str] = []

    def servers_in(self, directory: str, exclude: Iterable[int] = (), uid: int | None = None) -> list[int]:
        self.asked.append(directory)
        pids = self.polls.pop(0) if len(self.polls) > 1 else self.polls[0]
        return [pid for pid in pids if pid not in set(exclude)]


@dataclass
class Harness:
    runtime: Runtime
    chdirs: list[str]
    out: io.StringIO
    err: io.StringIO


def harness(tmp_path: Path, servers: list[list[int]] | None = None, **overrides: Any) -> Harness:
    """A Runtime whose execs raise Exec instead of replacing the test process."""
    table = Servers(servers or [[]])
    chdirs: list[str] = []
    out, err = io.StringIO(), io.StringIO()
    fields: dict[str, Any] = {
        "execve": fake_exec,
        "execvpe": fake_exec,
        "chdir": chdirs.append,
        "sleep": lambda _seconds: None,
        "processes": lambda: table,
        "states": StateStore(tmp_path / "state"),
        "trust": Trust(),
        "user_shell": lambda: "/bin/bash",
        "pid": lambda: 4242,
        "out": out,
        "err": err,
    }
    fields.update(overrides)
    return Harness(Runtime(**fields), chdirs, out, err)


def config_for(home: Path, project_dir: Path, extra: str = "") -> Path:
    return write_config(home / "config.toml", f'[[project]]\ndir = "{project_dir}"\nname = "work"\n{extra}')


def test_reenters_through_login_shell(home: Path, project_dir: Path, tmp_path: Path) -> None:
    config = config_for(home, project_dir)
    with pytest.raises(Exec) as exec_:
        run("work", environ={"PATH": "/bin"}, runtime=harness(tmp_path).runtime, config_path=config)
    assert exec_.value.path == "/bin/bash"
    assert exec_.value.argv == [
        "/bin/bash",
        "-lc",
        'exec "$0" "$@"',
        sys.executable,
        "-P",
        "-m",
        "claude_rc",
        "exec",
        "work",
    ]
    assert exec_.value.env[REENTRY_MARK] == "1"


def test_reentry_command_passes_arguments_not_code(tmp_path: Path) -> None:
    command = launcher.reentry_command("x", "/bin/sh")
    out = subprocess.run([*command[:3], "printf", "%s|", "a b", "$(boom)"], capture_output=True, text=True, check=True)
    assert out.stdout == "a b|$(boom)|"


@pytest.mark.parametrize(
    ("user_shell", "expected"),
    [("/bin/zsh", "/bin/zsh"), ("/usr/bin/fish", None), ("zsh", None), ("", None)],
)
def test_login_shell_choice(user_shell: str, expected: str | None) -> None:
    chosen = launcher.login_shell(user_shell)
    assert chosen == expected if expected else chosen.endswith("bash")


def test_execs_claude_in_the_folder(home: Path, project_dir: Path, tmp_path: Path) -> None:
    config = config_for(home, project_dir, 'claude = "/opt/claude"\ncapacity = 4\n[project.env]\nX = "1"\n')
    h = harness(tmp_path)
    environ = {REENTRY_MARK: "1", "PATH": "/bin", "ANTHROPIC_API_KEY": "k", "CLAUDECODE": "1"}
    with pytest.raises(Exec) as exec_:
        run("work", environ=environ, runtime=h.runtime, config_path=config)
    assert exec_.value.argv[:3] == ["/opt/claude", "remote-control", "--spawn"]
    assert "4" in exec_.value.argv
    assert exec_.value.env == {"PATH": "/bin", "X": "1", "PWD": str(project_dir)}
    assert h.chdirs == [str(project_dir)]
    state = h.runtime.states.read("work")
    assert state is not None
    assert state.pid == 4242
    assert state.fingerprint
    assert "ignoring ANTHROPIC_API_KEY" in h.err.getvalue()
    assert f"serving {project_dir}" in h.out.getvalue()


def test_without_login_shell_execs_directly(home: Path, project_dir: Path, tmp_path: Path) -> None:
    config = config_for(home, project_dir, 'login_shell = false\nclaude = "/opt/claude"\n')
    with pytest.raises(Exec) as exec_:
        run("work", environ={}, runtime=harness(tmp_path).runtime, config_path=config)
    assert exec_.value.path == "/opt/claude"


def test_waits_for_a_server_outside_claude_rc(home: Path, project_dir: Path, tmp_path: Path) -> None:
    config = config_for(home, project_dir)
    slept: list[float] = []
    h = harness(tmp_path, servers=[[77], [77], []], sleep=slept.append)
    with pytest.raises(Exec) as exec_:
        run("work", environ={REENTRY_MARK: "1"}, runtime=h.runtime, config_path=config)
    assert slept == [launcher.WAIT_POLL_SECONDS, launcher.WAIT_POLL_SECONDS]
    assert exec_.value.argv == launcher.self_command("work")  # starts over to read the config again
    assert h.runtime.states.read("work") == RunState(pid=4242, waiting_for=(77,))
    assert "waiting for it to exit" in h.out.getvalue()


@pytest.mark.parametrize(
    ("extra", "message"),
    [("enabled = false\n", "enabled = false"), ('spawn = "worktree"\n', "needs a git repository")],
)
def test_config_problems_exit_78(home: Path, project_dir: Path, tmp_path: Path, extra: str, message: str) -> None:
    h = harness(tmp_path)
    config = config_for(home, project_dir, extra)
    assert run("work", environ={REENTRY_MARK: "1"}, runtime=h.runtime, config_path=config) == EX_CONFIG
    assert message in h.err.getvalue()


def test_unknown_project_and_missing_folder_exit_78(home: Path, tmp_path: Path) -> None:
    config = config_for(home, tmp_path / "gone")
    assert run("nope", environ={}, runtime=harness(tmp_path).runtime, config_path=config) == EX_CONFIG
    assert run("work", environ={REENTRY_MARK: "1"}, runtime=harness(tmp_path).runtime, config_path=config) == EX_CONFIG
    assert run("work", environ={}, runtime=harness(tmp_path).runtime, config_path=home / "missing.toml") == EX_CONFIG


def test_exec_failure_is_retried(home: Path, project_dir: Path, tmp_path: Path) -> None:
    def missing(path: str, argv: list[str], env: Mapping[str, str]) -> NoReturn:
        raise FileNotFoundError(path)

    h = harness(tmp_path, execvpe=missing)
    assert run("work", environ={REENTRY_MARK: "1"}, runtime=h.runtime, config_path=config_for(home, project_dir)) == 1
    assert EX_FAILURE == 1
    assert "cannot start" in h.err.getvalue()


def test_plan_launch_warns_about_trust(project_dir: Path) -> None:
    project = make_project(directory=str(project_dir))
    plan = plan_launch(project, {}, "claude", Trust(trusted=False))
    assert "workspace trust" in plan.warnings[0]
    assert plan_launch(project, {}, "claude", Trust(trusted=None)).warnings == []


def test_plan_launch_missing_folder() -> None:
    with pytest.raises(ConfigError, match="does not exist"):
        plan_launch(make_project(directory="/nonexistent/x"), {}, "claude", Trust())


def test_default_runtime_uses_the_real_system() -> None:
    rt = Runtime()
    assert rt.pid() > 0
    assert rt.user_shell()


def test_looks_for_other_servers_by_real_path(home: Path, project_dir: Path, tmp_path: Path) -> None:
    link = tmp_path / "link"
    link.symlink_to(project_dir)
    config = write_config(home / "config.toml", f'[[project]]\ndir = "{link}"\nname = "work"\n')
    h = harness(tmp_path)
    with pytest.raises(Exec):
        run("work", environ={REENTRY_MARK: "1"}, runtime=h.runtime, config_path=config)
    table = h.runtime.processes()
    assert isinstance(table, Servers)
    assert table.asked == [str(project_dir)]  # what /proc/<pid>/cwd reports
    assert h.chdirs == [str(link)]


def test_an_environment_exec_refuses_is_a_config_error(home: Path, project_dir: Path, tmp_path: Path) -> None:
    def refuse(path: str, argv: list[str], env: Mapping[str, str]) -> NoReturn:
        raise ValueError("illegal environment variable name")

    h = harness(tmp_path, execvpe=refuse)
    assert run("work", environ={REENTRY_MARK: "1"}, runtime=h.runtime, config_path=config_for(home, project_dir)) == 78
