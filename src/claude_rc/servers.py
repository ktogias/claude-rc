"""Observing configured servers: their unit, their live sessions, and what they were started with."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from claude_rc.errors import ClaudeRcError
from claude_rc.procs import ProcessTable
from claude_rc.state import StateStore
from claude_rc.systemd import Systemd, UnitInfo


@dataclass(frozen=True)
class Observation:
    unit: UnitInfo
    sessions: int = 0
    fingerprint: str | None = None  # what the current process started with, when recorded
    waiting_for: tuple[int, ...] = ()

    @property
    def name(self) -> str:
        return self.unit.name


def observe(names: Iterable[str], systemd: Systemd, procs: ProcessTable, states: StateStore) -> dict[str, Observation]:
    observations = {}
    for name in names:
        unit = systemd.info(name)
        run = states.current(name, unit.pid)
        observations[name] = Observation(
            unit=unit,
            sessions=procs.sessions_of(unit.pid),
            fingerprint=run.fingerprint if run else None,
            waiting_for=run.waiting_for if run else (),
        )
    return observations


def ensure_idle(observations: Mapping[str, Observation], verb: str, force: bool) -> None:
    """Refuse an action that would end live sessions, unless forced."""
    busy = [f"{name} ({obs.sessions} session(s))" for name, obs in observations.items() if obs.sessions]
    if busy and not force:
        raise ClaudeRcError(f"not {verb}: {', '.join(busy)} would lose running sessions; add --force to do it anyway")
