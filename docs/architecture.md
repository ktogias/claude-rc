# Architecture

claude-rc is a small CLI plus a systemd template unit. Running servers don't depend on the CLI:
systemd keeps them up, and the CLI only reads and changes state.

## Runtime picture

```
claude-rc.target  (WantedBy=default.target; starts at boot with linger)
 ├─ claude-rc@one.service ── MainPID: claude remote-control --spawn same-dir …   (cwd ~/Projects/one)
 │                            ├─ claude --sdk-url …   (a session started from claude.ai)
 │                            └─ claude --sdk-url …
 └─ claude-rc@two.service ── MainPID: claude remote-control --spawn worktree …   (cwd ~/Projects/two)
```

Starting an instance runs `python -P -m claude_rc exec <name>` (the launcher), which ends by
exec'ing `claude`. The pid never changes, so the server *is* the unit's main process:

1. **Load the project.** An unknown name, a missing folder or `worktree` outside git exits with 78.
   The unit has `RestartPreventExitStatus=78`, so a config error doesn't loop.
2. **Re-enter through the login shell** (`login_shell = true`): exec
   `bash -lc 'exec "$0" "$@"' python -P -m claude_rc exec <name>`, marked so it happens once. The
   command reaches the shell as arguments, never as code to parse.
3. **Plan the launch.** Build the exact argv, folder and environment. Drop `ANTHROPIC_API_KEY` and
   `CLAUDECODE`, and add the project's `env`.
4. **Wait for a server outside claude-rc** in the same folder. Claude Code refuses a second one
   ("already served by a terminal `claude remote-control`"). The launcher records that it is waiting,
   polls every 10 s, and when the other server exits it execs itself again, so a config change made
   meanwhile counts.
5. **Record and exec.** Write `$XDG_RUNTIME_DIR/claude-rc/<name>.json` (pid and a fingerprint of
   the options), then `chdir` and exec `claude remote-control …`.

The unit restarts the server whenever it exits (`Restart=always`). The delay grows from 5 s to 5 min
(`RestartSteps`, `RestartMaxDelaySec`), and there is no start limit.

## Code layout

```
src/claude_rc/
  cli.py          argument parsing; each command wired to the real system through a Context
  launcher.py     `exec`: what the unit runs
  sync.py         plan_sync (pure) and apply_sync
  status.py       collect (gathers) and render (formats)
  doctor.py       checks, each with a fix
  installer.py    units from package data, the first config, linger
  servers.py      Observation of a configured server; the "live sessions" guard
  config.py       schema, validation, Project model (pure)
  config_edit.py  add and remove entries as text; atomic writes
  systemd.py      Systemd protocol; UserSystemd = systemctl/journalctl --user
  procs.py        snapshot of /proc: servers, sessions, working directories
  claude.py       Claude Code facts: binary, version, login, workspace trust
  state.py        per-server runtime records
  paths.py        every location, read from the environment
  errors.py       ClaudeRcError, ConfigError
  data/           claude-rc@.service.in, claude-rc.target, config.example.toml
```

Dependencies point one way. The CLI and the use cases (launcher, sync, status, doctor, installer)
depend on the model (config) and on adapters (systemd, procs, claude, state, paths). The model
depends on nothing that touches the system. Use cases receive their adapters as arguments, so tests
use in-memory fakes for systemd and a temporary `/proc` tree.

## Design decisions

**One unit per folder, not one supervisor.** systemd already does supervision, restart policy,
logging, boot ordering and resource accounting. A template unit gets all of that for free. It also
keeps servers running when the CLI is not installed correctly, and keeps the CLI stateless.

**No tmux.** `claude remote-control` runs fine without a terminal and logs plain lines, so it can be
the unit's main process. There is no screen to scrape and nothing to keep alive besides the server.

**Exec, don't wrap.** The launcher replaces itself instead of supervising a child, so signals,
exit codes and `MainPID` are the server's own.

**The interpreter is fixed at install.** `ExecStart` names the Python interpreter claude-rc was
installed in (`-P` keeps the working directory off `sys.path`). Any installer works (uv tool, pipx,
pip, a virtualenv), and the service runs exactly the code the CLI runs.

**Plans are pure.** `plan_sync` maps (config, observations) to actions, so every reconciliation
decision is unit-tested and can be shown with `--dry-run` before it runs.

**Protect live sessions.** Stopping or restarting a server interrupts its sessions. Every command
that would do that checks for them first and requires `--force`. The default startup session lets
Claude Code recover the environment and its sessions when systemd brings the server back.

**The config is trusted only if only you can change it.** It decides what runs as you, so it is
checked like `~/.ssh/config`.

**Paths mean the same thing everywhere.** Config paths must be absolute (or start with `~`), and
folders are compared by real path, because the service and the CLI run with different working
directories and environments, and the kernel reports a process's folder with symlinks resolved.

**Fail closed.** If systemd can't be asked about a server, commands stop with an error rather than
assume it is stopped, so the live-sessions check can't be skipped by accident.

## What claude-rc relies on in Claude Code

These are observations of Claude Code's behaviour, not documented interfaces. The tests pin them, and
[troubleshooting](troubleshooting.md) says what breaks if they change.

| Relies on | Used for |
|---|---|
| `claude remote-control` flags: `--spawn`, `--capacity`, `--[no-]create-session-in-dir`, `--permission-mode`, `--remote-control-session-name-prefix`, `--settings` | the server command line |
| The output line `… Environment ID: env_…` | `status` shows the environment; its absence means "not serving yet" |
| The refusal "already served by a terminal `claude remote-control`" | explained in `status`; avoided by waiting |
| Server processes have `remote-control` as their first or second argument; sessions carry `--sdk-url` | finding servers and counting sessions in `/proc` |
| `~/.claude.json` (or `$CLAUDE_CONFIG_DIR/.claude.json`) → `projects[<real path>].hasTrustDialogAccepted`, where a trusted folder covers the folders below it | the trust check in `doctor`, `status` and `add` |
| `/proc/<pid>/cwd` of a server is its folder's real path | matching servers to folders, so a folder reached through a symlink still matches |
| `claude auth status --json` → `loggedIn`, `authMethod` | the login check in `doctor` |
