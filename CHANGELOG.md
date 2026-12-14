# Changelog

All notable changes are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- Enable Claude Code's session recovery by default so restarting a managed server can recover its
  Remote Control environment and sessions. The 0.1.0 example set `create_session_in_dir = false`,
  which archives sessions on shutdown. Existing configs can set it to `true` or use the new default.

## [0.1.0] - 2026-12-11

First release.

### Added

- One `claude remote-control` server per configured folder, as the systemd user service
  `claude-rc@<name>.service` under `claude-rc.target`. It starts at boot with linger, restarts with
  growing back-off and has no start limit.
- `~/.config/claude-rc/config.toml` with `[defaults]` and per-project options: spawn mode, capacity,
  session pre-creation, permission mode, session name prefix, settings file, extra arguments, login
  shell, environment and claude binary.
- Commands: `status`, `list`, `add`, `remove`, `sync` (with `--restart` and `--dry-run`),
  `start`, `stop`, `restart`, `logs`, `doctor`, `install`, `uninstall`.
- Servers start through the login shell, so sessions get the terminal's PATH and variables.
- A server waits while a `claude remote-control` started by hand serves its folder, and takes over
  when that one exits.
- Commands that would end live sessions require `--force`.
- `status` shows each server's claude.ai environment and live session count, explains why a
  server is not serving yet, and reports servers started outside claude-rc.
- The config is refused when another user could change it (group write is accepted for a user-private
  group). Config paths must be absolute or start with `~`; folders are compared by real path.
- `doctor` checks the login of every Claude Code account the projects use, the systemd version, the
  units, linger and workspace trust (a trusted folder above counts).

[Unreleased]: https://github.com/ktogias/claude-rc/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/ktogias/claude-rc/releases/tag/v0.1.0
