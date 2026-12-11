#!/usr/bin/env bash
# Install claude-rc from this checkout with uv (or pipx), then install its systemd units.
# Arguments are passed on to `claude-rc install` (e.g. --no-sync).
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if command -v uv >/dev/null 2>&1; then
    uv tool install --force --reinstall "$here"
    bin_dir="$(uv tool dir --bin)"
elif command -v pipx >/dev/null 2>&1; then
    pipx install --force "$here"
    bin_dir="${PIPX_BIN_DIR:-$HOME/.local/bin}"
else
    echo "install.sh needs uv (https://docs.astral.sh/uv/) or pipx" >&2
    exit 1
fi

exec "$bin_dir/claude-rc" install "$@"
