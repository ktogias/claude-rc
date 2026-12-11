from __future__ import annotations

from pathlib import Path

import pytest

from claude_rc.claude import TrustStore
from claude_rc.config import parse_config
from claude_rc.errors import ClaudeRcError
from claude_rc.state import RunState, StateStore
from claude_rc.status import (
    ForeignServer,
    StatusReport,
    collect,
    environment_id,
    format_duration,
    render,
)
from tests.conftest import FakeProc, FakeSystemd

READY_LOG = [
    "claude-rc: a: serving /srv/a: claude remote-control --spawn same-dir",
    "[t] Serving /srv/a · Spawn mode: same-dir · Environment ID: env_01abc",
    "[t] Ready",
]


class Trust(TrustStore):
    def __init__(self, untrusted: set[str] = frozenset()) -> None:  # type: ignore[assignment]
        super().__init__(Path("/nonexistent"))
        self.untrusted = untrusted

    def is_trusted(self, directory: str, config_dir: str | None = None) -> bool | None:
        return directory not in self.untrusted


@pytest.fixture
def folders(tmp_path: Path) -> dict[str, Path]:
    found = {}
    for name in ("a", "b", "c"):
        found[name] = tmp_path / name
        found[name].mkdir()
    return found


def config_text(folders: dict[str, Path]) -> str:
    return "".join(f'[[project]]\ndir = "{folder}"\n' for folder in folders.values()) + (
        '[[project]]\ndir = "/nonexistent/d"\nenabled = false\n'
    )


def test_environment_id() -> None:
    assert environment_id(READY_LOG) == "env_01abc"
    assert environment_id(["Ready"]) is None


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(-5, "0s"), (42, "42s"), (125, "2m05s"), (3 * 3600 + 300, "3h05m"), (2 * 86400 + 3600, "2d01h")],
)
def test_format_duration(seconds: float, text: str) -> None:
    assert format_duration(seconds) == text


def test_collect_and_render(systemd: FakeSystemd, procfs: FakeProc, folders: dict[str, Path], tmp_path: Path) -> None:
    config = parse_config(config_text(folders))
    a, b, c = (config.require(name) for name in ("a", "b", "c"))
    systemd.put("a", active="active", sub="running", pid=100, boot="enabled", started_at=1000.0, invocation="1")
    systemd.logs["a"] = READY_LOG
    systemd.put("b", active="active", sub="running", pid=200, boot="enabled", started_at=1000.0, invocation="2")
    systemd.logs["b"] = [
        "claude-rc: b: serving",
        "Error: This folder is already served",
        "Exiting in about 60 seconds.",
    ]
    systemd.put("c", active="activating", sub="auto-restart", boot="enabled")
    systemd.put("stale", active="active", sub="running", pid=400)
    states = StateStore(tmp_path / "state")
    states.write("a", RunState(pid=100, fingerprint="old"))
    procfs.add(100, ["claude", "remote-control"], cwd=a.dir)
    procfs.add(101, ["claude", "--sdk-url", "x"], ppid=100)
    procfs.add(300, ["claude", "remote-control"], cwd=b.dir)  # started by hand in a terminal
    procfs.add(301, ["claude", "--sdk-url", "y"], ppid=300)

    report = collect(config, systemd=systemd, procs=procfs.table(), states=states, trust=Trust({c.dir}))
    by_name = {server.name: server for server in report.servers}
    assert list(by_name) == ["a", "b", "c", "d", "stale"]
    assert (by_name["a"].state, by_name["a"].environment, by_name["a"].sessions) == ("running", "env_01abc", 1)
    assert by_name["b"].state == "starting"
    assert by_name["c"].state == "restarting"
    assert by_name["d"].state == "stopped"
    assert report.foreign == (ForeignServer("b", 300, 1),)

    text = render(report, verbose=True, now=1000.0 + 3725)
    lines = text.splitlines()
    assert lines[0].split() == ["NAME", "STATE", "BOOT", "PID", "UP", "SESSIONS", "ENVIRONMENT", "DIR"]
    assert lines[1].split()[:7] == ["a", "running", "enabled", "100", "1h02m", "1", "env_01abc"]
    notes = text.split("\n\n", 1)[1]
    assert "a: config changed since it started" in notes
    assert "b: not serving yet: Error: This folder is already served" in notes
    assert "c: exited; restarts automatically" in notes
    assert "c: no workspace trust recorded" in notes
    assert "d: enabled = false in the config" in notes
    assert "d: folder /nonexistent/d is missing" in notes
    assert "stale: not in the config" in notes
    assert "b: a `claude remote-control` started outside claude-rc serves this folder (pid 300, 1 session(s))" in notes
    assert "a: last log line: [t] Ready" in notes


def test_collect_filters_by_name(
    systemd: FakeSystemd, procfs: FakeProc, folders: dict[str, Path], tmp_path: Path
) -> None:
    config = parse_config(config_text(folders))
    procfs.add(300, ["claude", "remote-control"], cwd=config.require("b").dir)
    report = collect(
        config, systemd=systemd, procs=procfs.table(), states=StateStore(tmp_path), trust=Trust(), names=["a"]
    )
    assert [server.name for server in report.servers] == ["a"]
    assert report.foreign == ()


def test_waiting_and_failed_states(
    systemd: FakeSystemd, procfs: FakeProc, folders: dict[str, Path], tmp_path: Path
) -> None:
    config = parse_config(config_text(folders))
    systemd.put("a", active="active", sub="running", pid=100, invocation="1")
    systemd.logs["a"] = ["claude-rc: a: ... waiting for it to exit"]
    systemd.put("b", active="failed", sub="failed")
    states = StateStore(tmp_path)
    states.write("a", RunState(pid=100, waiting_for=(300,)))
    report = collect(config, systemd=systemd, procs=procfs.table(), states=states, trust=Trust(), names=["a", "b"])
    a, b = report.servers
    assert a.state == "waiting"
    assert a.notes == ()
    assert b.state == "failed"
    assert "failed (see `claude-rc logs b`)" in b.notes[0]


def test_render_empty() -> None:
    assert "claude-rc add" in render(StatusReport(servers=()))


def test_unknown_names_are_an_error(
    systemd: FakeSystemd, procfs: FakeProc, folders: dict[str, Path], tmp_path: Path
) -> None:
    config = parse_config(config_text(folders))
    with pytest.raises(ClaudeRcError, match="unknown project"):
        collect(
            config, systemd=systemd, procs=procfs.table(), states=StateStore(tmp_path), trust=Trust(), names=["typo"]
        )


def test_foreign_server_found_through_a_symlinked_folder(
    systemd: FakeSystemd, procfs: FakeProc, folders: dict[str, Path], tmp_path: Path
) -> None:
    link = tmp_path / "link-a"
    link.symlink_to(folders["a"])
    config = parse_config(f'[[project]]\ndir = "{link}"\nname = "a"\n')
    procfs.add(300, ["claude", "remote-control"], cwd=folders["a"])  # the kernel reports the real path
    report = collect(config, systemd=systemd, procs=procfs.table(), states=StateStore(tmp_path), trust=Trust())
    assert report.foreign == (ForeignServer("a", 300, 0),)
