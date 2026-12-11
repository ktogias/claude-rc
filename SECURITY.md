# Security policy

## Supported versions

Only the latest release gets security fixes.

## Reporting a vulnerability

Do not report a vulnerability, exploit or anything sensitive in a public issue. Use GitHub's
[private vulnerability reporting](https://github.com/ktogias/claude-rc/security/advisories/new)
for this repository.

Include what can be shared safely: the affected version or commit, what you expected and what
happened, a minimal reproduction with secrets and private data removed, and the likely impact.

There is no response-time guarantee and no bounty. Reports are handled on a best-effort basis, and
fixes are published with an advisory once a release is out.

## Security model

claude-rc runs Claude Code as you, with your permissions, to let you work on your machine from
claude.ai/code and the Claude app. Anyone who can use your Claude account can therefore run commands
in the folders you serve. Choose the folders and `permission_mode` with that in mind.

What claude-rc does to keep that boundary:

- **It only runs a config that only you can change.** It refuses a config file, or its folder, that
  belongs to another user or is writable by group or others.
- **It never builds shell code from config values.** Commands are argument lists. The login-shell
  step passes the command to the shell as arguments, and the service runs Python with `-P`, so the
  working directory can't shadow its modules.
- **It only acts on your own processes.** It looks for other Remote Control servers among
  processes owned by your user.
- **It keeps secrets out of logs.** Values in `env` are passed to the server and never logged;
  `extra_args` are logged, so don't put secrets there. `ANTHROPIC_API_KEY` is dropped.
- **It writes runtime records to `$XDG_RUNTIME_DIR` only,** in a folder created with mode 0700, and
  new config files with mode 0600.
- **It has no runtime dependencies.** In CI and releases, development tools come from `uv.lock`,
  the build backend from the hashed `build-constraints.txt`, uv itself is a fixed version, GitHub
  Actions are pinned to commit SHAs, and release artifacts carry build provenance attestations.

The systemd units are deliberately not sandboxed (`ProtectSystem=`, `NoNewPrivileges=` and similar).
Sessions are meant to do what you could do in a terminal, including `sudo` if you allow it.
