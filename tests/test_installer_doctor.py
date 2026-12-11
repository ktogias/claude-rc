from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from claude_rc import installer
from claude_rc.claude import TrustStore
from claude_rc.doctor import Check, Probes, check_claude, check_systemd, render, run_checks
from claude_rc.errors import ClaudeRcError
from claude_rc.systemd import TARGET, TEMPLATE
from tests.conftest import FakeSystemd, write_config

# installer


@pytest.mark.parametrize(
    ("argument", "written"),
    [
        ("/usr/bin/python3", "/usr/bin/python3"),
        ("/opt/my tools/python", '"/opt/my tools/python"'),
        ("/opt/100%/$HOME/python", "/opt/100%%/$$HOME/python"),
    ],
)
def test_systemd_quote(argument: str, written: str) -> None:
    assert installer.systemd_quote(argument) == written


@pytest.mark.parametrize("argument", ['/a"b', "/a'b", "/a\\b", "/a\nb"])
def test_systemd_quote_refuses_what_systemd_cannot_run(argument: str) -> None:
    with pytest.raises(ClaudeRcError, match="systemd cannot run"):
        installer.systemd_quote(argument)


def test_rendered_units_run_this_interpreter() -> None:
    units = installer.rendered_units("/venv/bin/python")
    assert "ExecStart=/venv/bin/python -P -m claude_rc exec %i\n" in units[TEMPLATE]
    assert installer.EXEC_START_PLACEHOLDER not in units[TEMPLATE]
    assert "WantedBy=default.target" in units[TARGET]


def test_install_and_remove_units(systemd: FakeSystemd) -> None:
    written = installer.install_units(systemd)  # type: ignore[arg-type]
    assert sorted(path.name for path in written) == sorted([TEMPLATE, TARGET])
    assert installer.outdated_units(systemd.unit_dir) == []
    assert ("daemon-reload", ()) in systemd.calls
    systemd.calls.clear()
    assert installer.install_units(systemd) == []  # type: ignore[arg-type]
    assert ("daemon-reload", ()) not in systemd.calls
    assert ("enable-target", ()) in systemd.calls
    (systemd.unit_dir / TARGET).write_text("changed")
    assert installer.outdated_units(systemd.unit_dir) == [TARGET]
    removed = installer.remove_units(systemd)  # type: ignore[arg-type]
    assert sorted(path.name for path in removed) == sorted([TEMPLATE, TARGET])
    assert installer.remove_units(systemd) == []  # type: ignore[arg-type]


def test_create_config(home: Path) -> None:
    path = home / ".config" / "claude-rc" / "config.toml"
    assert installer.create_config() == path
    assert path.stat().st_mode & 0o777 == 0o600
    assert "[defaults]" in path.read_text()
    assert installer.create_config() is None


def test_linger(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = iter(["yes\n", "no\n", "\n"])

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, next(answers), "")

    monkeypatch.setattr(subprocess, "run", run)
    assert installer.linger_enabled("me") is True
    assert installer.linger_enabled("me") is False
    assert installer.linger_enabled("me") is None

    def broken(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError(command[0])

    monkeypatch.setattr(subprocess, "run", broken)
    assert installer.linger_enabled() is None
    assert installer.current_user()


# doctor


def probes(
    version: str | None = "2.1 (Claude Code)", auth: dict[str, object] | None = None, linger: bool | None = True
) -> Probes:
    login = {"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "max"} if auth is None else auth
    return Probes(version=lambda _: version, auth_status=lambda _binary, _account: login, linger=lambda: linger)


def statuses(checks: list[Check]) -> list[str]:
    return [check.status for check in checks]


def test_check_claude() -> None:
    assert statuses(check_claude("claude", None, probes())) == ["ok", "ok"]
    assert statuses(check_claude("claude", None, probes(version=None))) == ["fail"]
    failing = check_claude("claude", None, probes(auth={"loggedIn": True, "authMethod": "api-key"}))
    assert statuses(failing) == ["ok", "fail"]
    assert "claude auth login" in failing[1].hint
    unreadable = Probes(version=lambda _: "1", auth_status=lambda _binary, _account: None)
    assert statuses(check_claude("claude", "/accounts/b", unreadable)) == ["ok", "warn"]
    assert "CLAUDE_CONFIG_DIR=/accounts/b" in check_claude("claude", "/accounts/b", probes())[1].message


def test_check_systemd(systemd: FakeSystemd) -> None:
    systemd.systemd_version = 250
    checks = check_systemd(systemd, probes(linger=False))  # type: ignore[arg-type]
    # linger, two units, systemd version, target
    assert statuses(checks) == ["fail", "fail", "fail", "warn", "ok"]
    assert "missing" in checks[1].message
    assert "older versions retry every 5 s" in checks[3].hint
    installer.install_units(systemd)  # type: ignore[arg-type]
    systemd.systemd_version = 257
    systemd.target = "disabled"
    systemd.env = {"ANTHROPIC_API_KEY": "x"}
    assert statuses(check_systemd(systemd, probes())) == ["ok", "ok", "ok", "ok", "fail", "warn"]  # type: ignore[arg-type]


def test_run_checks_and_render(systemd: FakeSystemd, home: Path, tmp_path: Path) -> None:
    trusted, untrusted = tmp_path / "t", tmp_path / "u"
    trusted.mkdir()
    untrusted.mkdir()
    config = write_config(
        home / "config.toml",
        f'[[project]]\ndir = "{trusted}"\n[[project]]\ndir = "{untrusted}"\nspawn = "worktree"\n'
        '[[project]]\ndir = "/nonexistent/x"\n'
        '[[project]]\ndir = "/nonexistent/off"\nenabled = false\n'
        '[project.env]\nCLAUDE_CONFIG_DIR = "/accounts/unused"\n',
    )

    class Trust(TrustStore):
        def is_trusted(self, directory: str, config_dir: str | None = None) -> bool | None:
            return directory == str(trusted)

    installer.install_units(systemd)  # type: ignore[arg-type]
    checks = run_checks(systemd, config, Trust(), probes())  # type: ignore[arg-type]
    # claude (2, one account: the disabled project's is not checked), systemd (5), config (1),
    # then t trusted; u untrusted and not git; x missing; off skipped
    assert statuses(checks) == ["ok"] * 9 + ["fail"] * 3 + ["ok"]
    text = render(checks)
    assert "[ok  ] claude binary" in text
    assert "CLAUDE_CONFIG_DIR" not in text
    assert "[FAIL] u: workspace trust" in text
    assert 'use spawn = "same-dir"' in text
    assert "/nonexistent/x does not exist" in text
    assert "off: enabled = false, not checked" in text


def test_run_checks_with_a_broken_config(systemd: FakeSystemd, home: Path) -> None:
    checks = run_checks(systemd, home / "missing.toml", TrustStore(), probes())  # type: ignore[arg-type]
    assert checks[-1].status == "fail"
    assert "no config" in checks[-1].message
