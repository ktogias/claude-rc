# claude-rc

[![CI](https://github.com/ktogias/claude-rc/actions/workflows/ci.yml/badge.svg)](https://github.com/ktogias/claude-rc/actions/workflows/ci.yml)
[![CodeQL](https://github.com/ktogias/claude-rc/actions/workflows/codeql.yml/badge.svg)](https://github.com/ktogias/claude-rc/actions/workflows/codeql.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)

Keep [`claude remote-control`](https://code.claude.com/docs/en/remote-control) running for a
chosen list of folders on a Linux machine, as systemd user services. Every folder stays available on
claude.ai/code and in the Claude app, through reboots, crashes and logouts, with no terminal open.

```console
$ claude-rc
NAME        STATE    BOOT     PID     UP     SESSIONS  ENVIRONMENT                   DIR
my-project  running  enabled  741239  2d04h  2         env_01AbCdEfGhIjKlMnOpQrStUv  ~/Projects/my-project
work-api    running  enabled  742105  2d04h  0         env_01WxYzAbCdEfGhIjKlMnOpQr  ~/Work/api
notes       waiting  enabled  953990  12s    0         -                             ~/notes

* notes: a `claude remote-control` started outside claude-rc serves this folder (pid 3497058, 4 session(s)); claude-rc's server waits until it exits
```

> claude-rc is an independent community tool. It is not made, endorsed or supported by Anthropic.
> "Claude" and "Claude Code" are Anthropic's names; they appear here only to say what this tool runs.

## Why

A Remote Control server serves the one folder it was started in, so each folder needs its own
long-running `claude remote-control` process. That is fine in a terminal, but a machine you reach from
your phone should keep those servers up by itself. claude-rc turns a short config file into one
systemd user service per folder and watches over them:

- **A chosen list of folders**, each with its own options (spawn mode, capacity, permission mode,
  environment).
- **Starts at boot** (with linger), **restarts on failure** with growing back-off, never gives up.
- **Recovers Remote Control sessions** on restart within Claude Code's resume window.
- **The server is the service's main process**: no tmux, no wrapper loop, logs in the journal.
- **Same environment as your terminal**: servers start through your login shell, so sessions find
  the same tools on PATH.
- **Plays well with manual use**: if you start `claude remote-control` yourself in one of the
  folders, claude-rc waits and takes over within seconds of it exiting.
- **Careful with live work**: anything that would end running sessions asks for `--force`.
- **Small and dependency-free**: Python standard library only, `systemctl` and `journalctl`.

## Requirements

- Linux with systemd user services. systemd 254 or newer is recommended: older versions work, but
  restart delays stay at 5 s instead of growing.
- Python 3.11 or newer.
- [Claude Code](https://code.claude.com/docs) logged in with a claude.ai subscription
  (`claude auth login`). Remote Control refuses API keys and `setup-token` logins.
- Workspace trust accepted for each folder, or for a folder above it (run `claude` there once and
  answer the prompt).

## Install

```bash
uv tool install git+https://github.com/ktogias/claude-rc     # or: pipx install git+https://github.com/ktogias/claude-rc
claude-rc install                                            # systemd units + ~/.config/claude-rc/config.toml
loginctl enable-linger "$USER"                               # once: start at boot, not at login
claude-rc add ~/Projects/my-project                          # serve a folder (repeat per folder)
claude-rc doctor                                             # check login, linger, units, trust, config
```

From a clone, `./install.sh` does the first two steps with uv or pipx.

The service runs the Python interpreter claude-rc was installed with. After moving or recreating
that installation, run `claude-rc install` again to point the units at it.

## Use

| Command | What it does |
|---|---|
| `claude-rc` / `claude-rc status [NAME…] [-v]` | State, PID, uptime, live sessions and claude.ai environment of every server, plus anything that needs attention |
| `claude-rc add DIR [--name N] [--spawn MODE] [--permission-mode M] [--no-start]` | Add a folder to the config and start its server |
| `claude-rc remove NAME [--force]` | Remove it from the config and stop its server |
| `claude-rc sync [--restart] [--force] [--dry-run]` | Apply the config after editing it by hand |
| `claude-rc start\|stop\|restart NAME… \| --all [--force]` | Control servers |
| `claude-rc logs NAME [-f] [-n N]` | A server's log (journalctl) |
| `claude-rc list [-v]` | The configured projects (`-v`: the exact command each runs) |
| `claude-rc doctor` | Check everything a server needs, with a fix for each problem |
| `claude-rc install \| uninstall [--force]` | Install or remove the systemd units (uninstall keeps the config) |

`stop`, `restart`, `remove`, `uninstall` and `sync --restart` refuse to end a server that has live
sessions unless you add `--force`, because its sessions end with it.

Plain systemd works too: `systemctl --user status 'claude-rc@*'`,
`journalctl --user -u claude-rc@my-project -f`, `systemctl --user restart claude-rc.target`.

## Configure

`~/.config/claude-rc/config.toml`:

```toml
[defaults]
spawn = "same-dir"              # same-dir | worktree | session
capacity = 32                   # max concurrent sessions per server
create_session_in_dir = true    # enables session recovery across server restarts
permission_mode = ""            # "" = the project's and your own Claude Code settings
login_shell = true              # start through `bash -l`, like a terminal

[[project]]
dir = "~/Projects/my-project"

[[project]]
dir = "~/Work/api"
name = "work-api"               # defaults to the folder name
spawn = "worktree"              # any [defaults] key can be set per project
```

Every option is described in [docs/configuration.md](docs/configuration.md). After editing, run
`claude-rc sync`.

## How it works

`claude-rc@<name>.service` runs `python -m claude_rc exec <name>`. It reads the config, re-enters
through your login shell, checks the folder, and then replaces itself with
`claude remote-control …` in that folder. The server is the service's main process, so systemd
restarts it when it exits and the journal has its output. All instances belong to
`claude-rc.target`, which starts at boot. [docs/architecture.md](docs/architecture.md) has the
details and the design decisions.

Good to know:

- **Sessions are offline while their server is stopped.** With the default
  `create_session_in_dir = true`, Claude Code can resume the same environment and its sessions when
  the service comes back, within its [resume window](https://code.claude.com/docs/en/remote-control#resume-sessions-after-stopping-the-server)
  of about four hours. Local conversations stay in Claude Code's history.
- **After a hard kill or a power cut** Anthropic may still list the old server as connected for a
  few minutes. claude-rc keeps retrying, and `claude-rc status` shows the reason meanwhile.
- **claude-rc relies on what Claude Code prints and on its command lines** (the `Environment ID`
  line, the `--sdk-url` flag of sessions). A Claude Code release can change these.
  [docs/troubleshooting.md](docs/troubleshooting.md) says what to check.

## Alternatives

| | Difference |
|---|---|
| `claude daemon` with `remoteControl` in `~/.claude/daemon.json` | The right idea, but as of Claude Code 2.1.345 it never starts the servers ([anthropics/claude-code#81456](https://github.com/anthropics/claude-code/issues/81456)), and its service mode is disabled. |
| [dixonSolutions/claude-rc-daemon](https://github.com/dixonSolutions/claude-rc-daemon) | Serves every git repository under some folders, in tmux. It can also turn Remote Control on in every session. |
| [gabelev/claude-rc-server](https://github.com/gabelev/claude-rc-server) | A per-repository systemd template running tmux, for a VPS where every repository is under one folder. |
| [hsoerensen/claude-control](https://github.com/hsoerensen/claude-control) | One generated unit per project, installed one at a time. |

## Uninstall

```bash
claude-rc uninstall          # stops every server and removes the units; keeps the config
uv tool uninstall claude-rc  # or: pipx uninstall claude-rc
```

## Contributing

Issues and pull requests are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) covers the development
setup and checks. Report vulnerabilities privately, as described in [SECURITY.md](SECURITY.md).

## License

[Apache License 2.0](LICENSE). See [NOTICE](NOTICE).
