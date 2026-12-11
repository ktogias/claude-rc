from __future__ import annotations

import io
from pathlib import Path

import pytest

from claude_rc import __version__, cli, doctor, installer, launcher
from claude_rc.claude import TrustStore
from claude_rc.cli import Context, main
from claude_rc.procs import Proc, ProcessTable
from claude_rc.state import StateStore
from tests.conftest import FakeSystemd


class Trust(TrustStore):
    def is_trusted(self, directory: str, config_dir: str | None = None) -> bool | None:
        return not directory.endswith("untrusted")


class Session:
    """A Context with fakes and a buffer for output; `run` executes a command line."""

    def __init__(self, home: Path, systemd: FakeSystemd, processes: list[Proc] | None = None) -> None:
        self.out = io.StringIO()
        self.commands: list[list[str]] = []
        self.ctx = Context(
            systemd=systemd,  # type: ignore[arg-type]
            states=StateStore(home / "state"),
            trust=Trust(home / ".claude.json"),
            processes=lambda: ProcessTable(processes or []),
            config_path=home / ".config" / "claude-rc" / "config.toml",
            run=self._run,
            linger=lambda: False,
            out=self.out,
        )

    def _run(self, command: list[str]) -> int:
        self.commands.append(command)
        return 0

    def __call__(self, *argv: str) -> int:
        self.out.truncate(0)
        self.out.seek(0)
        return main(list(argv), self.ctx)

    @property
    def text(self) -> str:
        return self.out.getvalue()


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    path = tmp_path / "work"
    path.mkdir()
    return path


@pytest.fixture
def session(home: Path, systemd: FakeSystemd) -> Session:
    return Session(home, systemd)


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--version"])
    assert __version__ in capsys.readouterr().out


def test_install_add_status_remove_uninstall(session: Session, systemd: FakeSystemd, folder: Path) -> None:
    assert session("install") == 0
    assert "created" in session.text
    assert "linger is off" in session.text
    assert session.ctx.config_path.exists()

    assert session("add", str(folder), "--spawn", "same-dir", "--permission-mode", "acceptEdits") == 0
    assert "added work" in session.text
    assert "+ work: started" in session.text
    assert systemd.info("work").is_up

    assert session() == 0  # status is the default command
    assert session.text.splitlines()[1].split()[:2] == ["work", "starting"]

    assert session("list", "-v") == 0
    assert "--permission-mode acceptEdits" in session.text

    assert session("sync") == 0
    assert "nothing to change" in session.text

    assert session("remove", "work") == 0
    assert not systemd.info("work").is_up
    assert str(folder) not in session.ctx.config_path.read_text()

    assert session("uninstall") == 0
    assert "kept the config" in session.text


def test_add_validations(session: Session, folder: Path, tmp_path: Path) -> None:
    assert session("install", "--no-sync") == 0
    assert session("add", str(tmp_path / "missing")) == 1
    assert session("add", str(folder), "--spawn", "worktree") == 1
    untrusted = tmp_path / "untrusted"
    untrusted.mkdir()
    assert session("add", str(untrusted), "--no-start") == 0
    assert "no workspace trust" in session.text


def test_add_creates_the_config_when_missing(session: Session, folder: Path) -> None:
    session.ctx.systemd.install()  # type: ignore[attr-defined]
    assert session("add", str(folder)) == 0
    assert "[defaults]" in session.ctx.config_path.read_text()


def test_sync_needs_installed_units(session: Session, folder: Path) -> None:
    installer.create_config(session.ctx.config_path)
    assert session("sync") == 1


def test_sync_dry_run_and_restart(session: Session, systemd: FakeSystemd, folder: Path) -> None:
    session("install", "--no-sync")
    session("add", str(folder), "--no-start")
    assert session("sync", "--dry-run") == 0
    assert "(dry run) + work: started" in session.text
    assert not systemd.info("work").is_up


def test_start_stop_restart(home: Path, systemd: FakeSystemd, folder: Path) -> None:
    session = Session(home, systemd, [Proc(9, 5001, 0, ("claude", "--sdk-url", "x"))])
    session("install", "--no-sync")
    session("add", str(folder))
    assert systemd.info("work").pid == 5001  # the fake session above is its child
    assert session("stop", "work") == 1  # would end a session
    assert session("stop", "work", "--force") == 0
    assert session("start", "--all") == 0
    assert "started: work" in session.text
    assert session("restart", "--all", "--force") == 0
    assert session("start") == 1
    assert session("start", "nope") == 1


def test_logs(session: Session) -> None:
    assert session("logs", "work", "-f", "-n", "5") == 0
    assert session.commands == [["journalctl", "--user", "--unit=claude-rc@work.service", "--lines=5", "--no-pager",
                                 "--follow"]]  # fmt: skip
    assert session("logs", "../etc") == 1


def test_doctor(session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "run_checks", lambda *_: [doctor.Check("fail", "broken")])
    assert session("doctor") == 1
    assert "[FAIL] broken" in session.text
    monkeypatch.setattr(doctor, "run_checks", lambda *_: [doctor.Check("ok", "fine")])
    assert session("doctor") == 0


def test_exec_delegates_to_the_launcher(session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def fake_run(name: str, config_path: Path) -> int:
        calls.append((name, config_path))
        return 78

    monkeypatch.setattr(launcher, "run", fake_run)
    assert session("exec", "work") == 78
    assert calls == [("work", session.ctx.config_path)]


def test_errors_are_one_line(session: Session, capsys: pytest.CaptureFixture[str]) -> None:
    assert session("status") == 1
    assert capsys.readouterr().err.startswith("claude-rc: no config at")


def test_keyboard_interrupt(session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupted(*_: object) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "cmd_status", interrupted)
    assert main(["status"], session.ctx) == 130


def test_default_context_is_real() -> None:
    ctx = Context()
    assert ctx.config_path.name == "config.toml"


def test_python_dash_m_entry_point() -> None:
    import subprocess
    import sys

    result = subprocess.run(
        [sys.executable, "-P", "-m", "claude_rc", "--version"], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0
    assert result.stdout.strip() == f"claude-rc {__version__}"
