#!/usr/bin/env bash
# End-to-end test against a real systemd user manager, with a stand-in for `claude`.
#
# It installs claude-rc's units into the current user's systemd, so it only runs where that is
# harmless: in CI, or when CLAUDE_RC_E2E=1 is set on purpose. Needs claude-rc on PATH.
set -euo pipefail

if [[ "${CI:-}" != "true" && "${CLAUDE_RC_E2E:-}" != "1" ]]; then
    echo "refusing to run: this installs systemd user units (set CLAUDE_RC_E2E=1 to run anyway)" >&2
    exit 2
fi

work="$(mktemp -d)"
export CLAUDE_RC_CONFIG="$work/config/config.toml"
foreign_pid=""

cleanup() {
    [[ -n "$foreign_pid" ]] && kill "$foreign_pid" 2>/dev/null || true
    claude-rc uninstall --force >/dev/null 2>&1 || true
    systemctl --user unset-environment CLAUDE_RC_CONFIG || true
    rm -rf "$work"
}
trap cleanup EXIT

step() { printf '\n== %s\n' "$*"; }
fail() {
    printf 'FAIL: %s\n' "$*" >&2
    claude-rc status -v >&2 || true
    journalctl --user --unit='claude-rc@*' --no-pager -n 50 >&2 || true
    exit 1
}

# Wait up to $1 seconds for `claude-rc status <name>` to show a line matching $3.
wait_for() {
    local seconds="$1" name="$2" pattern="$3"
    for _ in $(seq "$seconds"); do
        claude-rc status "$name" 2>/dev/null | grep -Eq "$pattern" && return 0
        sleep 1
    done
    fail "$name did not reach /$pattern/ within ${seconds}s"
}

main_pid() { systemctl --user show -p MainPID --value "claude-rc@$1.service"; }

# A stand-in for claude: answers --version and auth, and as a server prints what the real one
# prints, then stays up. It loops instead of exec'ing sleep, so its command line still says
# `claude remote-control` and process detection sees it as a server.
mkdir -p "$work/bin" "$work/alpha" "$work/beta"
cat >"$work/bin/claude" <<'EOF'
#!/bin/sh
case "$1" in
    --version) echo "0.0.0 (fake Claude Code)" ;;
    auth) echo '{"loggedIn": true, "authMethod": "claude.ai", "subscriptionType": "max"}' ;;
    remote-control)
        echo "[t] Serving $PWD · Spawn mode: same-dir · Max concurrent sessions: 32 · Environment ID: env_e2e$$"
        echo "[t] Ready"
        trap 'exit 0' TERM INT
        while :; do sleep 1 & wait $!; done ;;
    *) exit 1 ;;
esac
EOF
chmod +x "$work/bin/claude"
mkdir -p "$(dirname "$CLAUDE_RC_CONFIG")"
printf '[defaults]\nclaude = "%s"\n' "$work/bin/claude" >"$CLAUDE_RC_CONFIG"
# The service reads the same config path.
systemctl --user set-environment CLAUDE_RC_CONFIG="$CLAUDE_RC_CONFIG"

step "install"
claude-rc install --no-sync
systemd-analyze --user verify "$HOME/.config/systemd/user/claude-rc@.service" ||
    fail "unit does not verify"
[[ "$(systemctl --user is-enabled claude-rc.target)" == enabled ]] || fail "target not enabled"

step "add a folder: its server starts and registers"
claude-rc add "$work/alpha"
wait_for 30 alpha 'alpha +running +enabled .* env_e2e'
first="$(main_pid alpha)"
[[ "$(readlink "/proc/$first/cwd")" == "$work/alpha" ]] ||
    fail "server does not run in its folder"
tr '\0' ' ' <"/proc/$first/cmdline" | grep -q -- "remote-control --spawn same-dir" ||
    fail "server is not the claude process itself"

step "a crashed server is restarted"
kill -9 "$first"
for _ in $(seq 30); do
    pid="$(main_pid alpha)"
    [[ "$pid" != 0 && "$pid" != "$first" ]] && break
    sleep 1
done
wait_for 30 alpha 'alpha +running'

step "stop and start"
claude-rc stop alpha
wait_for 10 alpha 'alpha +stopped'
claude-rc start alpha
wait_for 30 alpha 'alpha +running'

step "a folder served outside claude-rc: wait, then take over"
(cd "$work/beta" && exec "$work/bin/claude" remote-control >/dev/null) &
foreign_pid=$!
sleep 1
claude-rc add "$work/beta"
wait_for 30 beta 'beta +waiting'
claude-rc status beta | grep -q "started outside claude-rc" || fail "foreign server not reported"
kill "$foreign_pid"
foreign_pid=""
wait_for 40 beta 'beta +running .* env_e2e'

step "config change is detected and applied"
sed -i 's|^dir = "\(.*\)/beta"$|dir = "\1/beta"\ncapacity = 3|' "$CLAUDE_RC_CONFIG"
claude-rc sync | grep -q "beta: config changed" || fail "change not reported"
claude-rc sync --restart | grep -q "beta: restarted" || fail "change not applied"
wait_for 30 beta 'beta +running'
tr '\0' ' ' <"/proc/$(main_pid beta)/cmdline" | grep -q -- "--capacity 3" || fail "new capacity not in use"

step "remove and doctor"
claude-rc remove alpha
[[ "$(systemctl --user is-enabled claude-rc@alpha.service 2>/dev/null || true)" != enabled ]] ||
    fail "alpha still enabled"
claude-rc doctor | tee "$work/doctor.txt" || true
grep -q "\[ok  \] login: claude.ai" "$work/doctor.txt" || fail "doctor did not read the login"

step "uninstall"
claude-rc uninstall
[[ ! -e "$HOME/.config/systemd/user/claude-rc@.service" ]] || fail "unit left behind"

printf '\nall end-to-end checks passed\n'
