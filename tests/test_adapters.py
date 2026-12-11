"""Tests for the modules that touch the system: paths, claude, procs, state and systemd."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from claude_rc import claude, paths
from claude_rc.errors import ClaudeRcError
from claude_rc.state import RunState, StateStore
from claude_rc.systemd import TARGET, UnitInfo, UserSystemd, journal_command, name_of, unit_for
from tests.conftest import FakeProc

# paths


def test_locations_follow_the_environment(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert paths.config_path() == home / ".config" / "claude-rc" / "config.toml"
    assert paths.unit_dir() == home / ".config" / "systemd" / "user"
    assert paths.claude_json_path() == home / ".claude.json"
    monkeypatch.setenv("CLAUDE_RC_CONFIG", "/etc/x.toml")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/opt/claude")
    assert paths.config_path() == Path("/etc/x.toml")
    assert paths.claude_json_path() == Path("/opt/claude/.claude.json")
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    assert str(paths.runtime_dir()).startswith("/run/user/")


def test_expand_and_tilde(home: Path) -> None:
    assert paths.expand("~/a/") == f"{home}/a"
    assert paths.expand("/srv/../srv/b") == "/srv/b"
    assert paths.expand("/$HOME/b") == "/$HOME/b"  # variables are not expanded
    assert paths.tilde(f"{home}/a") == "~/a"
    assert paths.tilde(str(home)) == "~"
    assert paths.tilde(f"{home}x/a") == f"{home}x/a"


@pytest.mark.parametrize(("path", "allowed"), [("/a", True), ("~/a", True), ("a", False), ("$HOME/a", False)])
def test_config_paths_are_absolute_or_home(path: str, allowed: bool) -> None:
    assert paths.is_config_path(path) is allowed


# claude


def test_find_claude(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert claude.find_claude("~/bin/claude") == f"{home}/bin/claude"
    monkeypatch.setenv("PATH", "")
    assert claude.find_claude() == "claude"
    binary = home / ".local" / "bin" / "claude"
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    assert claude.find_claude() == str(binary)


def test_git_root(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "sub").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    assert claude.git_root(str(repo / "sub")) == str(repo)
    assert claude.git_root(str(tmp_path)) is None
    assert claude.git_root(str(tmp_path / "missing")) is None


def test_trust_store(tmp_path: Path) -> None:
    trusted = tmp_path / "trusted"
    (trusted / "child" / "deeper").mkdir(parents=True)
    (tmp_path / "other").mkdir()
    (tmp_path / "link").symlink_to(trusted)
    state = tmp_path / ".claude.json"
    state.write_text(json.dumps({"projects": {str(trusted): {"hasTrustDialogAccepted": True}}}))
    store = claude.TrustStore(state)
    assert store.is_trusted(str(trusted)) is True
    assert store.is_trusted(str(trusted / "child" / "deeper")) is True  # a trusted folder above counts
    assert store.is_trusted(str(tmp_path / "link" / "child")) is True  # matched by real path
    assert store.is_trusted(str(tmp_path / "other")) is False


def test_trust_store_per_account(tmp_path: Path, home: Path) -> None:
    account = tmp_path / "account"
    account.mkdir()
    (account / ".claude.json").write_text(json.dumps({"projects": {"/srv/x": {"hasTrustDialogAccepted": True}}}))
    (home / ".claude.json").write_text(json.dumps({"projects": {}}))
    store = claude.TrustStore()
    assert store.is_trusted("/srv/x") is False
    assert store.is_trusted("/srv/x", config_dir=str(account)) is True


@pytest.mark.parametrize("content", ["not json", "[]", '{"projects": []}'])
def test_trust_store_unreadable_or_odd(tmp_path: Path, content: str) -> None:
    state = tmp_path / ".claude.json"
    state.write_text(content)
    expected = None if content == "not json" else False
    assert claude.TrustStore(state).is_trusted("/x") is expected
    assert claude.TrustStore(tmp_path / "missing.json").is_trusted("/x") is None


def _fake_claude(tmp_path: Path, body: str) -> str:
    script = tmp_path / "claude"
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(0o755)
    return str(script)


def test_version_and_auth_status(tmp_path: Path) -> None:
    binary = _fake_claude(
        tmp_path,
        'if [ "$1" = --version ]; then echo "9.9.9 (Claude Code)"; else echo \'{"loggedIn": true}\'; fi',
    )
    assert claude.version(binary) == "9.9.9 (Claude Code)"
    assert claude.auth_status(binary) == {"loggedIn": True}
    account = _fake_claude(tmp_path, 'printf \'{"dir": "%s"}\' "$CLAUDE_CONFIG_DIR"')
    assert claude.auth_status(account, config_dir="/accounts/b") == {"dir": "/accounts/b"}
    assert claude.version(str(tmp_path / "missing")) is None
    assert claude.auth_status(str(tmp_path / "missing")) is None
    assert claude.auth_status(_fake_claude(tmp_path, "echo '[1]'")) is None
    assert claude.version(_fake_claude(tmp_path, "exit 3")) is None


# procs


def test_process_table(procfs: FakeProc, tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    procfs.add(10, ["/usr/bin/claude", "remote-control", "--spawn", "same-dir"], cwd=project)
    procfs.add(11, ["claude", "--print", "--sdk-url", "https://x"], ppid=10, cwd=project)
    procfs.add(12, ["claude", "--print", "--sdk-url", "https://y"], ppid=10)
    procfs.add(13, ["bash", "-c", "ls"], ppid=11)
    procfs.add(20, ["codex", "app-server", "--remote-control"], cwd=project)
    procfs.add(21, ["claude", "remote-control"], cwd=tmp_path)
    (procfs.root / "self").mkdir()  # not a pid
    (procfs.root / "99").mkdir()  # vanished while reading
    table = procfs.table()
    assert sorted(proc.pid for proc in table.procs) == [10, 11, 12, 13, 20, 21]
    assert table.sessions_of(10) == 2
    assert table.sessions_of(0) == 0
    assert sorted(proc.pid for proc in table.servers()) == [10, 21]
    assert table.servers_in(str(project)) == [10]
    assert table.servers_in(str(project), exclude=[10]) == []
    assert table.servers(uid=-1) == []
    assert table.cwd(12) is None


def test_process_table_handles_parentheses_in_names(procfs: FakeProc) -> None:
    base = procfs.root / "7"
    base.mkdir()
    (base / "stat").write_text("7 (a) b) c) S 3 0 0")
    (base / "cmdline").write_bytes(b"x\0")
    assert procfs.table().procs[0].ppid == 3


# state


def test_state_store(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "run" / "claude-rc")
    assert store.read("x") is None
    store.write("x", RunState(pid=42, fingerprint="abc", waiting_for=(7,)))
    assert store.read("x") == RunState(pid=42, fingerprint="abc", waiting_for=(7,))
    assert store.current("x", 42) == RunState(pid=42, fingerprint="abc", waiting_for=(7,))
    assert store.current("x", 43) is None
    assert store.current("x", 0) is None
    assert (tmp_path / "run" / "claude-rc").stat().st_mode & 0o777 == 0o700
    (tmp_path / "run" / "claude-rc" / "x.json").write_text('{"pid": "nope"}')
    assert store.read("x") is None
    store.remove("x")
    store.remove("x")
    assert store.read("x") is None


def test_state_store_write_failure_is_ignored(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("")
    StateStore(blocker / "claude-rc").write("x", RunState(pid=1))  # cannot create a folder under a file


# systemd


class Recorder:
    """Stands in for subprocess.run: records commands and answers from a table."""

    def __init__(self, answers: dict[str, tuple[int, str]] | None = None) -> None:
        self.commands: list[list[str]] = []
        self.answers = answers or {}

    def __call__(self, command: Sequence[str], **_: Any) -> subprocess.CompletedProcess[str]:
        self.commands.append(list(command))
        joined = " ".join(command)
        for key, (code, out) in self.answers.items():
            if key in joined:
                return subprocess.CompletedProcess(command, code, out, "boom" if code else "")
        return subprocess.CompletedProcess(command, 0, "", "")


def test_unit_names() -> None:
    assert unit_for("a.b-c") == "claude-rc@a.b-c.service"
    assert name_of("claude-rc@a.b-c.service") == "a.b-c"
    assert name_of("claude-rc@.service") is None
    assert name_of("other@x.service") is None


def test_info_parses_show_output(tmp_path: Path) -> None:
    show = (
        "ActiveState=active\nSubState=running\nMainPID=42\nUnitFileState=enabled\nNRestarts=3\n"
        "ExecMainStartTimestampMonotonic=100000000\nInvocationID=abc\n"
    )
    run = Recorder({"show": (0, show)})
    clock = lambda: (1_700_000_500.0, 600.0)  # noqa: E731 - unix time 500 s after the server started
    info = UserSystemd(run, tmp_path, clock=clock).info("x")
    assert info == UnitInfo("x", "active", "running", 42, "enabled", 1_700_000_000.0, 3, "abc")
    assert info.is_up
    assert info.is_enabled
    assert not info.is_restarting
    assert not any(arg.startswith("--timestamp") for arg in run.commands[0])  # works before systemd 251


def test_info_of_unknown_unit(tmp_path: Path) -> None:
    run = Recorder({"show": (0, "ActiveState=\nMainPID=x\nExecMainStartTimestampMonotonic=0\n")})
    info = UserSystemd(run, tmp_path).info("x")
    assert (info.active, info.pid, info.started_at) == ("inactive", 0, None)


def test_info_fails_closed(tmp_path: Path) -> None:
    # Reading every unit as stopped would let stop/restart skip the live-sessions check.
    with pytest.raises(ClaudeRcError, match="systemctl --user show"):
        UserSystemd(Recorder({"show": (1, "")}), tmp_path).info("x")


def test_version(tmp_path: Path) -> None:
    assert UserSystemd(Recorder({"--version": (0, "systemd 257 (257.4-1)\n+PAM ...")}), tmp_path).version() == 257
    assert UserSystemd(Recorder({"--version": (1, "")}), tmp_path).version() is None


def test_restarting_state() -> None:
    assert UnitInfo("x", active="activating", sub="auto-restart").is_restarting


def test_instances_from_units_and_wants(tmp_path: Path) -> None:
    listed = "claude-rc@a.service loaded active running A\nclaude-rc@b.service loaded failed failed B\n\n"
    wants = tmp_path / f"{TARGET}.wants"
    wants.mkdir()
    (wants / "claude-rc@c.service").symlink_to("/dev/null")
    (wants / "unrelated.service").symlink_to("/dev/null")
    systemd = UserSystemd(Recorder({"list-units": (0, listed)}), tmp_path)
    assert systemd.instances() == {"a", "b", "c"}


def test_instances_without_wants_dir(tmp_path: Path) -> None:
    assert UserSystemd(Recorder(), tmp_path).instances() == set()


def test_unit_commands(tmp_path: Path) -> None:
    run = Recorder({"is-enabled": (0, "enabled\n"), "show-environment": (0, "A=1\nPATH=/bin\n")})
    systemd = UserSystemd(run, tmp_path)
    systemd.enable("a", "b")
    systemd.disable("a")
    systemd.start("a")
    systemd.stop("a")
    systemd.restart("a")
    systemd.daemon_reload()
    systemd.enable_target()
    systemd.disable_target()
    assert systemd.target_state() == "enabled"
    assert systemd.environment() == {"A": "1", "PATH": "/bin"}
    assert [command[2:] for command in run.commands[:8]] == [
        ["enable", "claude-rc@a.service", "claude-rc@b.service"],
        ["disable", "--now", "claude-rc@a.service"],
        ["start", "claude-rc@a.service"],
        ["stop", "claude-rc@a.service"],
        ["restart", "claude-rc@a.service"],
        ["daemon-reload"],
        ["enable", TARGET],
        ["disable", "--now", TARGET],
    ]


def test_failed_command_raises(tmp_path: Path) -> None:
    systemd = UserSystemd(Recorder({"start": (1, "")}), tmp_path)
    with pytest.raises(ClaudeRcError, match=re.escape("systemctl --user start claude-rc@a.service failed: boom")):
        systemd.start("a")


def test_journal_reads_the_current_invocation(tmp_path: Path) -> None:
    run = Recorder({"journalctl": (0, "one\n\ntwo\n")})
    systemd = UserSystemd(run, tmp_path)
    assert systemd.journal(UnitInfo("x")) == []
    assert systemd.journal(UnitInfo("x", invocation="abc"), lines=5) == ["one", "two"]
    assert "_SYSTEMD_INVOCATION_ID=abc" in run.commands[0]
    assert "--lines=5" in run.commands[0]


def test_journal_command() -> None:
    assert journal_command("x", 20, follow=False) == [
        "journalctl",
        "--user",
        "--unit=claude-rc@x.service",
        "--lines=20",
        "--no-pager",
    ]
    assert journal_command("x", 20, follow=True)[-1] == "--follow"
