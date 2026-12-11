from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from claude_rc.config import Config, parse_config
from claude_rc.errors import ClaudeRcError
from claude_rc.procs import ProcessTable
from claude_rc.servers import Observation, ensure_idle, observe
from claude_rc.state import RunState, StateStore
from claude_rc.sync import Action, apply_sync, plan_sync
from claude_rc.systemd import UnitInfo
from tests.conftest import FakeSystemd

CONFIG = """\
[[project]]
dir = "/srv/a"

[[project]]
dir = "/srv/b"

[[project]]
dir = "/srv/off"
enabled = false
"""

RUNNING: dict[str, Any] = {"active": "active", "sub": "running", "boot": "enabled", "pid": 10}


def config() -> Config:
    return parse_config(CONFIG)


def obs(name: str, sessions: int = 0, fingerprint: str | None = None, **unit: Any) -> Observation:
    return Observation(UnitInfo(name, **unit), sessions=sessions, fingerprint=fingerprint)


def verbs(actions: tuple[Action, ...]) -> list[tuple[str, str]]:
    return [(action.verb, action.name) for action in actions]


def test_fresh_install_enables_and_starts_everything_enabled() -> None:
    plan = plan_sync(config(), {})
    assert verbs(plan.actions) == [("enable", "a"), ("start", "a"), ("enable", "b"), ("start", "b")]
    assert plan.notices == ()


def test_steady_state_does_nothing() -> None:
    cfg = config()
    current = {name: obs(name, fingerprint=cfg.require(name).fingerprint(), **RUNNING) for name in ("a", "b")}
    assert plan_sync(cfg, current).actions == ()


def test_unknown_fingerprint_is_left_alone() -> None:
    assert plan_sync(config(), {name: obs(name, **RUNNING) for name in ("a", "b")}).actions == ()


def test_enabled_but_stopped_is_started_and_disabled_but_running_is_enabled() -> None:
    plan = plan_sync(config(), {"a": obs("a", boot="enabled"), "b": obs("b", active="active", pid=3)})
    assert verbs(plan.actions) == [("start", "a"), ("enable", "b")]


def test_removed_and_disabled_projects_are_stopped() -> None:
    current = {"gone": obs("gone", **RUNNING), "off": obs("off", boot="enabled"), "old": obs("old")}
    plan = plan_sync(config(), current, only={"gone", "off", "old"})
    assert verbs(plan.actions) == [("disable", "gone"), ("disable", "off")]


def test_removed_project_with_sessions_is_kept_unless_forced() -> None:
    current = {"gone": obs("gone", sessions=2, **RUNNING)}
    plan = plan_sync(config(), current, only={"gone"})
    assert plan.actions == ()
    assert "2 session(s) are running" in plan.notices[0]
    assert verbs(plan_sync(config(), current, only={"gone"}, force=True).actions) == [("disable", "gone")]


def test_changed_config_is_reported_then_restarted_on_request() -> None:
    current = {"a": obs("a", fingerprint="old", **RUNNING)}
    only = {"a"}
    assert "config changed" in plan_sync(config(), current, only=only).notices[0]
    assert verbs(plan_sync(config(), current, only=only, restart_changed=True).actions) == [("restart", "a")]


def test_changed_config_with_sessions_needs_force() -> None:
    current = {"a": obs("a", sessions=1, fingerprint="old", **RUNNING)}
    plan = plan_sync(config(), current, only={"a"}, restart_changed=True)
    assert plan.actions == ()
    assert "not restarted" in plan.notices[0]
    forced = plan_sync(config(), current, only={"a"}, restart_changed=True, force=True)
    assert verbs(forced.actions) == [("restart", "a")]


def test_apply_runs_each_action_and_reports(systemd: FakeSystemd) -> None:
    plan = plan_sync(config(), {"gone": obs("gone", **RUNNING)})
    messages: list[str] = []
    apply_sync(plan, systemd, messages.append)
    assert systemd.calls == [("disable", ("gone",)), ("enable", ("a",)), ("start", ("a",)), ("enable", ("b",)),
                             ("start", ("b",))]  # fmt: skip
    assert messages[0] == "- gone: stopped and disabled"


def test_observe_and_ensure_idle(systemd: FakeSystemd, tmp_path: Path) -> None:
    systemd.put("a", active="active", pid=10)
    states = StateStore(tmp_path)
    states.write("a", RunState(pid=10, fingerprint="f", waiting_for=(3,)))
    table = ProcessTable([])
    observed = observe(["a", "b"], systemd, table, states)
    assert observed["a"].fingerprint == "f"
    assert observed["a"].waiting_for == (3,)
    assert observed["b"].fingerprint is None
    assert observed["a"].name == "a"
    ensure_idle(observed, "stopping", force=False)
    busy = {"a": obs("a", sessions=2)}
    with pytest.raises(ClaudeRcError, match=r"not stopping: a \(2 session\(s\)\)"):
        ensure_idle(busy, "stopping", force=False)
    ensure_idle(busy, "stopping", force=True)
