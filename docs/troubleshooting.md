# Troubleshooting

Start with `claude-rc doctor`, then `claude-rc status -v`. The notes under the status table say what
each server is waiting for. `claude-rc logs NAME -f` shows the server's own output.

## A server shows `starting` with "not serving yet: Error: This folder is already served by a terminal `claude remote-control` on this device"

Claude Code thinks the folder is already being served. Either:

- a `claude remote-control` you started yourself is still running there. `claude-rc status` names
  it, and claude-rc normally waits for it (`waiting`). Close it, or stop it with `kill <pid>`;
- or the previous server was killed hard (SIGKILL, OOM, power cut) and Anthropic still lists it as
  connected. That expires on its own within a few minutes (about 4 in testing). The service keeps
  retrying meanwhile; nothing needs doing.

## A server keeps restarting

`claude-rc logs NAME` shows why. Common causes:

- **Not logged in, or logged in with an API key.** Run `claude auth login`. Remote Control needs a
  claude.ai subscription login.
- **No network at boot.** The server exits and systemd retries with a growing delay (at most 5 min).
- **Workspace trust not accepted.** Run `claude` in the folder (or a folder above it) once and accept
  the prompt. `claude-rc doctor` lists folders without trust. If the project's `env` sets
  `CLAUDE_CONFIG_DIR`, accept it under that account.

## A server is `failed` and does not come back

The launcher exited with 78, a config problem: the project is not in the config, its folder is
missing, `enabled = false`, or `spawn = "worktree"` outside git. Fix it, then `claude-rc start NAME`
(or `claude-rc sync`).

## Servers only start after I log in

Linger is off. `loginctl enable-linger "$USER"` lets your user services start at boot.

## Sessions can't find a tool that works in my terminal

Servers start through your login shell (`bash -l`). Variables that only your interactive
`~/.bashrc` sets, behind an interactive-shell check, are missing there. Move them to
`~/.bash_profile` or `~/.profile`, or set them in the config's `[defaults.env]`. Then restart the
server.

## `claude-rc status` shows `-` under ENVIRONMENT for a running server

The server has not printed its `Environment ID` line yet (it does within a second or two), or a
Claude Code release changed that line. If `claude-rc logs NAME` shows the server as `Ready` but
status never finds the ID, please open an issue with the log lines (environment IDs are safe to
share, but check for anything else private).

## Session counts look wrong

Sessions are counted as children of the server started with `--sdk-url`. If a Claude Code release
starts them differently, counts read 0, and the `--force` safety check can no longer see live
sessions. Please open an issue.

## After reinstalling or moving claude-rc, the services fail with "No such file or directory"

The units name the Python interpreter claude-rc was installed in. Run `claude-rc install` again to
rewrite them, then `claude-rc restart --all`.

## Starting over

```bash
claude-rc uninstall --force   # stops every server (and their sessions) and removes the units
claude-rc install             # reinstalls them and starts what the config lists
```
