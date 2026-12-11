"""The command line: argument parsing, and each command wired to the real system through a Context."""

from __future__ import annotations

import argparse
import shlex
import subprocess
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

from claude_rc import __version__, doctor, installer, launcher, paths, status
from claude_rc.claude import TrustStore, find_claude, git_root
from claude_rc.config import NAME_PATTERN, PERMISSION_MODES, SPAWN_MODES, Config, load_config
from claude_rc.config_edit import add_project, remove_project, write_atomic
from claude_rc.errors import ClaudeRcError
from claude_rc.procs import ProcessTable
from claude_rc.servers import Observation, ensure_idle, observe
from claude_rc.state import StateStore
from claude_rc.sync import apply_sync, plan_sync
from claude_rc.systemd import TARGET, TEMPLATE, UserSystemd, journal_command


@dataclass
class Context:
    """The real system as the commands see it; tests build one with fakes."""

    systemd: UserSystemd = field(default_factory=UserSystemd)
    states: StateStore = field(default_factory=StateStore)
    trust: TrustStore = field(default_factory=TrustStore)
    processes: Callable[[], ProcessTable] = ProcessTable.snapshot
    config_path: Path = field(default_factory=paths.config_path)
    run: Callable[[list[str]], int] = subprocess.call
    linger: Callable[[], bool | None] = installer.linger_enabled
    out: TextIO = field(default_factory=lambda: sys.stdout)

    def config(self) -> Config:
        return load_config(self.config_path)

    def say(self, text: str) -> None:
        print(text, file=self.out, flush=True)

    def observe(self, names: Iterable[str]) -> dict[str, Observation]:
        return observe(names, self.systemd, self.processes(), self.states)


Handler = Callable[[argparse.Namespace, Context], int]


def _require_units(ctx: Context) -> None:
    if not (ctx.systemd.unit_dir / TEMPLATE).exists():
        raise ClaudeRcError("the systemd units are not installed yet: run `claude-rc install`")


def _sync(
    ctx: Context,
    config: Config,
    *,
    restart: bool = False,
    force: bool = False,
    dry_run: bool = False,
    only: set[str] | None = None,
) -> int:
    _require_units(ctx)
    names = sorted(ctx.systemd.instances() | {project.name for project in config.projects})
    plan = plan_sync(config, ctx.observe(names), restart_changed=restart, force=force, only=only)
    for notice in plan.notices:
        ctx.say(notice)
    if dry_run:
        for action in plan.actions:
            ctx.say(f"(dry run) {action.message}")
    else:
        apply_sync(plan, ctx.systemd, ctx.say)
    if not plan.actions and not plan.notices:
        ctx.say("nothing to change")
    return 0


def _targets(args: argparse.Namespace, ctx: Context, config: Config) -> list[str]:
    if args.all:
        return [project.name for project in config.projects if project.enabled]
    if not args.names:
        raise ClaudeRcError("name one or more projects, or use --all")
    known = {project.name for project in config.projects} | ctx.systemd.instances()
    unknown = [name for name in args.names if name not in known]
    if unknown:
        raise ClaudeRcError(f"unknown project(s): {', '.join(unknown)} (see `claude-rc list`)")
    return list(args.names)


# Commands


def cmd_status(args: argparse.Namespace, ctx: Context) -> int:
    report = status.collect(
        ctx.config(), systemd=ctx.systemd, procs=ctx.processes(), states=ctx.states, trust=ctx.trust, names=args.names
    )
    ctx.say(status.render(report, verbose=args.verbose))
    return 0


def cmd_list(args: argparse.Namespace, ctx: Context) -> int:
    config = ctx.config()
    if not config.projects:
        ctx.say(f"no projects in {config.source}")
    width = max((len(project.name) for project in config.projects), default=0)
    for project in config.projects:
        disabled = "  (enabled = false)" if not project.enabled else ""
        ctx.say(f"{project.name.ljust(width)}  {paths.tilde(project.dir)}  spawn={project.spawn}{disabled}")
        if args.verbose:
            ctx.say(f"{''.ljust(width)}  {shlex.join([find_claude(project.claude), *project.server_args()])}")
    return 0


def cmd_sync(args: argparse.Namespace, ctx: Context) -> int:
    return _sync(ctx, ctx.config(), restart=args.restart, force=args.force, dry_run=args.dry_run)


def cmd_add(args: argparse.Namespace, ctx: Context) -> int:
    directory = paths.expand(args.dir)
    if not Path(directory).is_dir():
        raise ClaudeRcError(f"{directory} is not a directory")
    if ctx.config_path.exists():
        ctx.config()  # refuses an unsafe or invalid file before it is edited
        text = ctx.config_path.read_text(encoding="utf-8")
    else:
        text = installer.data_text("config.example.toml")
    options = {key: value for key, value in (("spawn", args.spawn), ("permission_mode", args.permission_mode)) if value}
    new_text, project = add_project(text, directory, args.name, options)
    if project.spawn == "worktree" and not git_root(directory):
        raise ClaudeRcError(f'{directory} is not a git repository, so spawn = "worktree" cannot work there')
    write_atomic(ctx.config_path, new_text)
    ctx.say(f"added {project.name} ({paths.tilde(directory)}) to {ctx.config_path}")
    if ctx.trust.is_trusted(directory, project.claude_config_dir) is False:
        ctx.say(f"warning: no workspace trust recorded for {directory}: run `claude` there once and accept it")
    return 0 if args.no_start else _sync(ctx, ctx.config(), only={project.name})


def cmd_remove(args: argparse.Namespace, ctx: Context) -> int:
    ctx.config().require(args.name)
    ensure_idle(ctx.observe([args.name]), "removing", args.force)
    write_atomic(ctx.config_path, remove_project(ctx.config_path.read_text(encoding="utf-8"), args.name))
    ctx.systemd.disable(args.name)
    ctx.states.remove(args.name)
    ctx.say(f"removed {args.name} from {ctx.config_path} and stopped its server")
    return 0


def cmd_start(args: argparse.Namespace, ctx: Context) -> int:
    names = _targets(args, ctx, ctx.config())
    ctx.systemd.start(*names)
    ctx.say(f"started: {', '.join(names)}")
    return 0


def cmd_stop(args: argparse.Namespace, ctx: Context) -> int:
    names = _targets(args, ctx, ctx.config())
    ensure_idle(ctx.observe(names), "stopping", args.force)
    ctx.systemd.stop(*names)
    ctx.say(f"stopped: {', '.join(names)} (they start again at boot, or with `claude-rc start` or `claude-rc sync`)")
    return 0


def cmd_restart(args: argparse.Namespace, ctx: Context) -> int:
    names = _targets(args, ctx, ctx.config())
    ensure_idle(ctx.observe(names), "restarting", args.force)
    ctx.systemd.restart(*names)
    ctx.say(f"restarted: {', '.join(names)}")
    return 0


def cmd_logs(args: argparse.Namespace, ctx: Context) -> int:
    if not NAME_PATTERN.fullmatch(args.name):
        raise ClaudeRcError(f"{args.name!r} is not a project name")
    return ctx.run(journal_command(args.name, args.lines, args.follow))


def cmd_doctor(args: argparse.Namespace, ctx: Context) -> int:
    checks = doctor.run_checks(ctx.systemd, ctx.config_path, ctx.trust)
    ctx.say(doctor.render(checks))
    return 1 if any(check.status == "fail" for check in checks) else 0


def cmd_install(args: argparse.Namespace, ctx: Context) -> int:
    for path in installer.install_units(ctx.systemd):
        ctx.say(f"installed {path}")
    ctx.say(f"enabled {TARGET}")
    if installer.create_config(ctx.config_path):
        ctx.say(f"created {ctx.config_path}: add folders with `claude-rc add DIR` (or edit it, then `claude-rc sync`)")
    if ctx.linger() is False:
        ctx.say("warning: linger is off, so servers start only once you log in; `loginctl enable-linger` fixes that")
    config = ctx.config()
    return 0 if args.no_sync or not config.projects else _sync(ctx, config)


def cmd_uninstall(args: argparse.Namespace, ctx: Context) -> int:
    names = sorted(ctx.systemd.instances())
    ensure_idle(ctx.observe(names), "uninstalling", args.force)
    if names:
        ctx.systemd.disable(*names)
    for name in names:
        ctx.states.remove(name)
        ctx.say(f"- {name}: stopped and disabled")
    for path in installer.remove_units(ctx.systemd):
        ctx.say(f"removed {path}")
    ctx.say(f"kept the config at {ctx.config_path}")
    return 0


def cmd_exec(args: argparse.Namespace, ctx: Context) -> int:
    return launcher.run(args.name, config_path=ctx.config_path)


# Parser


def _add_names(parser: argparse.ArgumentParser, force: bool) -> None:
    parser.add_argument("names", nargs="*", metavar="NAME")
    parser.add_argument("--all", action="store_true", help="every enabled project")
    if force:
        parser.add_argument("--force", action="store_true", help="even if that ends running sessions")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="claude-rc",
        description="Keep `claude remote-control` running for chosen directories, as systemd user services.",
        epilog=f"config: {paths.config_path()}",
    )
    parser.add_argument("--version", action="version", version=f"claude-rc {__version__}")
    parser.set_defaults(handler=cmd_status, names=[], verbose=False)
    sub = parser.add_subparsers(metavar="COMMAND")

    def command(name: str, handler: Handler, help_text: str) -> argparse.ArgumentParser:
        command_parser = sub.add_parser(name, help=help_text, description=help_text)
        command_parser.set_defaults(handler=handler)
        return command_parser

    p = command("status", cmd_status, "show every server (the default command)")
    p.add_argument("names", nargs="*", metavar="NAME")
    p.add_argument("-v", "--verbose", action="store_true", help="also show each server's last log line")

    p = command("list", cmd_list, "list the configured projects")
    p.add_argument("-v", "--verbose", action="store_true", help="also show the command each one runs")

    p = command("sync", cmd_sync, "start and enable configured servers; stop and disable the rest")
    p.add_argument("--restart", action="store_true", help="also restart servers whose config changed")
    p.add_argument("--force", action="store_true", help="even if that ends running sessions")
    p.add_argument("--dry-run", action="store_true", help="only show what would change")

    p = command("add", cmd_add, "add a folder to the config and start its server")
    p.add_argument("dir", metavar="DIR")
    p.add_argument("--name", help="service instance name (default: the folder name)")
    p.add_argument("--spawn", choices=SPAWN_MODES)
    p.add_argument("--permission-mode", choices=PERMISSION_MODES)
    p.add_argument("--no-start", action="store_true", help="only edit the config")

    p = command("remove", cmd_remove, "remove a project from the config and stop its server")
    p.add_argument("name", metavar="NAME")
    p.add_argument("--force", action="store_true", help="even if that ends running sessions")

    _add_names(command("start", cmd_start, "start servers"), force=False)
    _add_names(command("stop", cmd_stop, "stop servers until the next boot, start or sync"), force=True)
    _add_names(command("restart", cmd_restart, "restart servers (their sessions end)"), force=True)

    p = command("logs", cmd_logs, "show a server's log")
    p.add_argument("name", metavar="NAME")
    p.add_argument("-f", "--follow", action="store_true")
    p.add_argument("-n", "--lines", type=int, default=50)

    command("doctor", cmd_doctor, "check login, linger, units, trust and the config")

    p = command("install", cmd_install, "install the systemd units, create the config, then sync")
    p.add_argument("--no-sync", action="store_true", help="don't start anything yet")

    p = command("uninstall", cmd_uninstall, "stop every server and remove the units (keeps the config)")
    p.add_argument("--force", action="store_true", help="even if that ends running sessions")

    p = sub.add_parser("exec")  # what the systemd unit runs; not for people
    p.add_argument("name")
    p.set_defaults(handler=cmd_exec)
    return parser


def main(argv: Sequence[str] | None = None, context: Context | None = None) -> int:
    args = build_parser().parse_args(argv)
    handler: Handler = args.handler
    try:
        return handler(args, context or Context())
    except ClaudeRcError as error:
        print(f"claude-rc: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
