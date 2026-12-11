"""`claude-rc doctor`: everything a server needs, checked one by one, each with a fix."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from claude_rc import claude, installer
from claude_rc.claude import TrustStore, git_root
from claude_rc.config import Config, load_config
from claude_rc.errors import ConfigError
from claude_rc.paths import tilde
from claude_rc.systemd import TARGET, UserSystemd

Status = Literal["ok", "warn", "fail"]
MIN_SYSTEMD = 254  # RestartSteps= and RestartMaxDelaySec=
_STATUS_OF: dict[bool | None, Status] = {True: "ok", False: "fail", None: "warn"}


@dataclass(frozen=True)
class Check:
    status: Status
    message: str
    hint: str = ""


def _check(ok: bool | None, message: str, hint: str = "") -> Check:
    """ok=None means "could not tell", which warns instead of failing."""
    return Check(_STATUS_OF[ok], message, "" if ok else hint)


@dataclass
class Probes:
    """The facts doctor reads; tests replace them."""

    version: Callable[[str], str | None] = claude.version
    auth_status: Callable[[str, str | None], dict[str, object] | None] = claude.auth_status
    linger: Callable[[], bool | None] = installer.linger_enabled


def check_claude(binary: str, config_dir: str | None, probes: Probes) -> list[Check]:
    """The binary runs, and the account it uses (CLAUDE_CONFIG_DIR) has a claude.ai login."""
    version = probes.version(binary)
    checks = [
        _check(
            bool(version),
            f"claude binary: {binary} {version or ''}".rstrip(),
            'install Claude Code, or set claude = "/path/to/claude" in [defaults]',
        )
    ]
    if not version:
        return checks
    account = f" (CLAUDE_CONFIG_DIR={config_dir})" if config_dir else ""
    auth = probes.auth_status(binary, config_dir)
    if auth is None:
        return [*checks, _check(None, f"could not read `claude auth status`{account}")]
    logged_in = bool(auth.get("loggedIn")) and auth.get("authMethod") == "claude.ai"
    method, plan = auth.get("authMethod") or "none", auth.get("subscriptionType") or "unknown"
    detail = f"login: {method}, plan {plan}{account}"
    return [
        *checks,
        _check(logged_in, detail, "Remote Control needs a claude.ai subscription login: `claude auth login`"),
    ]


def check_systemd(systemd: UserSystemd, probes: Probes) -> list[Check]:
    linger = probes.linger()
    state = {True: "on", False: "off", None: "unknown"}[linger]
    checks = [
        _check(
            linger,
            f"linger: {state} (servers start at boot, before you log in)",
            "`loginctl enable-linger` starts them at boot",
        )
    ]
    outdated = installer.outdated_units(systemd.unit_dir)
    for unit in installer.rendered_units():
        path = systemd.unit_dir / unit
        state = "missing" if not path.exists() else "outdated" if unit in outdated else "current"
        checks.append(_check(state == "current", f"unit {path}: {state}", "`claude-rc install` writes it"))
    version = systemd.version()
    checks.append(
        _check(
            True if version and version >= MIN_SYSTEMD else None,
            f"systemd {version or 'version unknown'}",
            f"systemd {MIN_SYSTEMD}+ lengthens the delay between restarts; older versions retry every 5 s",
        )
    )
    target = systemd.target_state()
    checks.append(_check(target == "enabled", f"{TARGET}: {target}", "`claude-rc install` enables it"))
    if "ANTHROPIC_API_KEY" in systemd.environment():
        checks.append(
            _check(None, "ANTHROPIC_API_KEY is set for systemd user services (claude-rc drops it for servers)")
        )
    return checks


def check_config(path: Path) -> tuple[list[Check], Config | None]:
    try:
        config = load_config(path)
    except ConfigError as error:
        return [_check(False, f"config: {error}")], None
    return [_check(True, f"config: {path} ({len(config.projects)} project(s))")], config


def check_projects(config: Config, trust: TrustStore) -> list[Check]:
    checks = []
    for project in config.projects:
        if not project.enabled:
            checks.append(_check(True, f"{project.name}: enabled = false, not checked"))
            continue
        if not os.path.isdir(project.dir):
            checks.append(_check(False, f"{project.name}: {project.dir} does not exist"))
            continue
        checks.append(
            _check(
                trust.is_trusted(project.dir, project.claude_config_dir),
                f"{project.name}: workspace trust for {tilde(project.dir)}",
                f"run `claude` in {project.dir} once and accept the trust prompt",
            )
        )
        if project.spawn == "worktree":
            checks.append(
                _check(
                    bool(git_root(project.dir)),
                    f'{project.name}: git repository (spawn = "worktree")',
                    'use spawn = "same-dir" for a folder outside git',
                )
            )
    return checks


def run_checks(systemd: UserSystemd, config_path: Path, trust: TrustStore, probes: Probes | None = None) -> list[Check]:
    probes = probes or Probes()
    config_checks, config = check_config(config_path)
    checks = []
    for binary, config_dir in _accounts(config):
        checks += check_claude(binary, config_dir, probes)
    checks += check_systemd(systemd, probes) + config_checks
    return checks + check_projects(config, trust) if config else checks


def _accounts(config: Config | None) -> list[tuple[str, str | None]]:
    """Each distinct (claude binary, CLAUDE_CONFIG_DIR) the enabled projects use."""
    projects = [project for project in config.projects if project.enabled] if config else []
    found = {(claude.find_claude(project.claude), project.claude_config_dir) for project in projects}
    return sorted(found, key=lambda pair: (pair[0], pair[1] or "")) or [(claude.find_claude(), None)]


def render(checks: list[Check]) -> str:
    marks = {"ok": "ok  ", "warn": "warn", "fail": "FAIL"}
    lines = []
    for check in checks:
        lines.append(f"[{marks[check.status]}] {check.message}")
        if check.hint:
            lines.append(f"       {check.hint}")
    return "\n".join(lines)
