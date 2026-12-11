# Contributing to claude-rc

Thanks for helping. Bug reports, fixes, documentation and ideas are all welcome.

## Before you start

- For a bug, open an issue with `claude-rc doctor` and `claude-rc status -v` output (remove anything
  private) and the Claude Code version (`claude --version`).
- For a larger change or a new feature, open an issue first so we can agree on the approach.
- Security problems go through private reporting, never a public issue: see [SECURITY.md](SECURITY.md).

## Development setup

You need [uv](https://docs.astral.sh/uv/), and `shellcheck` for the shell scripts.

```bash
git clone https://github.com/ktogias/claude-rc && cd claude-rc
uv sync                      # creates .venv with the package (editable) and the dev tools from uv.lock
```

## Checks

CI runs all of these. Run them before you push:

```bash
uv run ruff check .                  # lint (complexity limit 8, security rules, docstrings…)
uv run ruff format --check .         # formatting (`uv run ruff format .` fixes it)
uv run mypy                          # strict type checking of src/ and tests/
uv run coverage run -m pytest        # tests; `uv run coverage report` must stay at 90% or more
shellcheck install.sh tests/e2e/run.sh
```

`tests/e2e/run.sh` runs the real thing against a systemd user manager, with a stand-in for `claude`.
It installs units into your own systemd, so it refuses to run outside CI unless you set
`CLAUDE_RC_E2E=1`. **Don't run it on a machine where you use claude-rc**: it uninstalls the units at
the end.

## Guidelines

- **Keep the layers apart.** Pure logic (config, sync planning, status formatting) never touches the
  system. Code that does goes through the adapters (`systemd.py`, `procs.py`, `claude.py`,
  `state.py`), which tests replace with fakes. [docs/architecture.md](docs/architecture.md) shows
  the layout.
- **Test behaviour, through the public functions.** Every change that alters behaviour comes with a
  test that fails without it.
- **No runtime dependencies.** The standard library only, so it installs anywhere Python 3.11 runs.
- **Never end live sessions silently.** Anything that stops or restarts a server must go through the
  `ensure_idle` check.
- **Anything that depends on Claude Code's output or command lines** goes in the table at the end of
  [docs/architecture.md](docs/architecture.md), with a test that pins it.
- **Messages for people** say what happened and what to do next, in one line.
- Update [CHANGELOG.md](CHANGELOG.md) under "Unreleased" for anything users notice.

## Pull requests

Keep each pull request to one change, with a description of what changed and why. CI must pass.
By contributing, you agree that your contributions are licensed under the
[Apache License 2.0](LICENSE), like the rest of the project.

## Releasing (maintainers)

1. Set `__version__` in `src/claude_rc/__init__.py`. Move the "Unreleased" notes in `CHANGELOG.md`
   under a `## [X.Y.Z] - YYYY-MM-DD` heading.
2. Commit, then tag and push: `git tag vX.Y.Z && git push origin vX.Y.Z`.
3. The release workflow checks that the tag matches the version, then tests, builds, attests and
   publishes a GitHub release with the changelog section as its notes.
