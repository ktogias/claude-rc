# Configuration

claude-rc reads one file: `~/.config/claude-rc/config.toml` (`$XDG_CONFIG_HOME/claude-rc/config.toml`,
or the path in `$CLAUDE_RC_CONFIG`). `claude-rc install` creates it from an
[annotated example](../src/claude_rc/data/config.example.toml).

The config decides which commands run as you, so claude-rc refuses it, like `ssh` refuses a loose
`~/.ssh/config`, when the file or its folder belongs to another user or can be changed by others
(`chmod go-w` fixes that). Group write is accepted when the group is your own private group, as on
systems with umask 002. A symlinked config (a dotfiles setup) is fine: edits go to the file it points
to.

After editing, apply it with `claude-rc sync`. Adding and removing with `claude-rc add` and
`claude-rc remove` edits the file for you and keeps everything else as written, comments included.

## Layout

```toml
[defaults]          # options for every project
spawn = "same-dir"

[defaults.env]      # environment variables for every project
FOO = "bar"

[[project]]         # one entry per folder
dir = "~/Projects/one"

[[project]]
dir = "~/Projects/two"
name = "two-worktrees"
spawn = "worktree"

[project.env]       # variables for the entry just above, merged over [defaults.env]
BAZ = "qux"
```

Unknown keys are errors, so a typo is reported instead of being ignored.

Paths are absolute or start with `~`; nothing else is expanded. A relative path or a `$VARIABLE`
would mean one folder to the service (which runs in your home folder with your login shell's
environment) and another to `claude-rc` run from wherever you are.

## Project keys

| Key | Required | Meaning |
|---|---|---|
| `dir` | yes | The folder to serve: an absolute path, or one starting with `~`. Each folder may appear once, also when reached through a symlink. |
| `name` | no | The service instance name: `claude-rc@<name>.service`. Letters, digits, `.`, `_` and `-`. Defaults to the folder name; set it when two folders share a name. |

## Options

Every option can be set in `[defaults]` and overridden in a `[[project]]`.

| Option | Default | Meaning |
|---|---|---|
| `enabled` | `true` | `false` keeps the entry in the file but stops and disables its server on the next `sync`. |
| `spawn` | `"same-dir"` | How the server runs sessions: `"same-dir"` (all share the folder), `"worktree"` (each new session gets its own git worktree; the folder must be in git), `"session"` (one session; when it ends the server exits and systemd starts a fresh one). |
| `capacity` | `32` | Max concurrent sessions per server (`same-dir` and `worktree`). |
| `create_session_in_dir` | `false` | Pre-create an empty session at every start. Off by default: the folder still shows on claude.ai/code and you start sessions there, and restarts don't leave empty sessions behind. |
| `permission_mode` | `""` | Permission mode for new sessions: `acceptEdits`, `auto`, `bypassPermissions`, `default`, `dontAsk` or `plan`. `""` leaves it to the project's and your own Claude Code settings. `bypassPermissions` lets sessions run anything without asking: only use it where that is acceptable. |
| `name_prefix` | `""` | Prefix for auto-generated session names. `""` keeps Claude Code's default (the hostname). |
| `settings` | `""` | A JSON settings file for new sessions (`--settings`): an absolute path or one starting with `~`. Claude Code reads it once at start. |
| `extra_args` | `[]` | More arguments for `claude remote-control`, e.g. `["--chrome"]`. They appear in the journal, so don't put secrets here; use `env`. |
| `login_shell` | `true` | Start through your login shell (`bash -l`, or your shell if it is sh-like), so servers and their sessions get the PATH and variables a terminal has. `false` uses systemd's much thinner environment. |
| `env` | `{}` | Extra environment variables for the server and its sessions. Names are letters, digits and `_`; values are strings. A project's `env` is merged over `[defaults.env]`. Setting `CLAUDE_CONFIG_DIR` here runs that project under another Claude Code account, and `doctor` and the trust checks follow it. |
| `claude` | `""` | Path to the `claude` binary (absolute or starting with `~`). `""` finds it on PATH or in `~/.local/bin`. |

`ANTHROPIC_API_KEY` is always removed from a server's environment: Remote Control refuses to start
with one, and it needs the claude.ai login instead.

## When changes take effect

`claude-rc sync`:

- starts and enables projects that are not running;
- stops and disables servers whose project was removed or set to `enabled = false`;
- lists running servers whose options changed. `claude-rc sync --restart` restarts them, but not one
  with live sessions unless you add `--force`.

`claude-rc sync --dry-run` shows the plan without doing anything.

## Files claude-rc writes

| Path | What |
|---|---|
| `~/.config/claude-rc/config.toml` (and `config.toml.bak`) | The config; `add` and `remove` keep the previous version as `.bak`. |
| `~/.config/systemd/user/claude-rc@.service`, `claude-rc.target` | The units, written by `claude-rc install`. |
| `$XDG_RUNTIME_DIR/claude-rc/<name>.json` | What each running server started with. Gone after a reboot. |
