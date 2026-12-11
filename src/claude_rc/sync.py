"""Making the running servers match the config: a pure plan, then its application.

Planning is a function of the config and what was observed, so every decision can be tested without
systemd and shown with `claude-rc sync --dry-run`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal

from claude_rc.config import Config, Project
from claude_rc.paths import tilde
from claude_rc.servers import Observation
from claude_rc.systemd import Systemd, UnitInfo

Verb = Literal["disable", "enable", "start", "restart"]


@dataclass(frozen=True)
class Action:
    verb: Verb
    name: str
    message: str


@dataclass(frozen=True)
class SyncPlan:
    actions: tuple[Action, ...] = ()
    notices: tuple[str, ...] = ()


def _plan_retired(name: str, obs: Observation, force: bool) -> tuple[list[Action], list[str]]:
    """A server systemd knows about that the config no longer runs."""
    if not (obs.unit.is_enabled or obs.unit.is_up):
        return [], []
    if obs.sessions and not force:
        return [], [
            f"! {name}: no longer configured, but {obs.sessions} session(s) are running; left alone (add --force)"
        ]
    return [Action("disable", name, f"- {name}: stopped and disabled")], []


def _plan_wanted(
    project: Project, obs: Observation, restart_changed: bool, force: bool
) -> tuple[list[Action], list[str]]:
    """A configured, enabled server."""
    name = project.name
    actions: list[Action] = []
    if not obs.unit.is_enabled:
        actions.append(Action("enable", name, f"+ {name}: starts at boot"))
    if not obs.unit.is_up:
        actions.append(Action("start", name, f"+ {name}: started ({tilde(project.dir)})"))
        return actions, []
    if obs.fingerprint in (None, project.fingerprint()):
        return actions, []
    if not restart_changed:
        return actions, [
            f"~ {name}: config changed; `claude-rc sync --restart` or `claude-rc restart {name}` applies it"
        ]
    if obs.sessions and not force:
        return actions, [
            f"~ {name}: config changed, but {obs.sessions} session(s) are running; not restarted (add --force)"
        ]
    return [*actions, Action("restart", name, f"~ {name}: restarted with the new config")], []


def plan_sync(
    config: Config,
    observations: Mapping[str, Observation],
    *,
    restart_changed: bool = False,
    force: bool = False,
    only: set[str] | None = None,
) -> SyncPlan:
    """What to do so that exactly the enabled projects run. `only` limits the plan to some names."""
    actions: list[Action] = []
    notices: list[str] = []

    def concerned(name: str) -> bool:
        return only is None or name in only

    for name in sorted(set(observations) - config.enabled_names):
        if concerned(name):
            new_actions, new_notices = _plan_retired(name, observations[name], force)
            actions += new_actions
            notices += new_notices
    for project in config.projects:
        if project.enabled and concerned(project.name):
            obs = observations.get(project.name) or Observation(UnitInfo(project.name))
            new_actions, new_notices = _plan_wanted(project, obs, restart_changed, force)
            actions += new_actions
            notices += new_notices
    return SyncPlan(tuple(actions), tuple(notices))


def apply_sync(plan: SyncPlan, systemd: Systemd, report: Callable[[str], None]) -> None:
    operations: dict[Verb, Callable[..., None]] = {
        "disable": systemd.disable,
        "enable": systemd.enable,
        "start": systemd.start,
        "restart": systemd.restart,
    }
    for action in plan.actions:
        operations[action.verb](action.name)
        report(action.message)
