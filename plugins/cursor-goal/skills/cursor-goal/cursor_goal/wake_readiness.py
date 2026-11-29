"""Wake continuation-readiness verdicts (status/doctor/agents).

Looks up helpers on :mod:`cursor_goal.wake` at call time so tests that
monkeypatch ``wake_mod._pid_alive`` (and similar) still apply.
"""

# pylint: disable=protected-access

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any


def _wake_module() -> Any:
    """Import wake at call time so this module can load before wake finishes."""
    import cursor_goal.wake as wake_mod  # isort: skip  # pylint: disable=import-outside-toplevel

    return wake_mod


def _heartbeat_stale(
    *,
    armed: bool,
    pid_alive: bool,
    last_emit_at: object,
    interval_s: object,
) -> bool:
    """True when the loop is alive but last_emit_at is older than 2× interval.

    Missing ``last_emit_at`` (armed but not yet emitted) is not stale.
    """
    if not armed or not pid_alive:
        return False
    if not last_emit_at or not isinstance(last_emit_at, str):
        return False
    wake_mod = _wake_module()
    try:
        stamped = datetime.fromisoformat(last_emit_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    if stamped.tzinfo is None:
        return False
    raw_interval = wake_mod.DEFAULT_INTERVAL_S
    if isinstance(interval_s, int) and not isinstance(interval_s, bool):
        raw_interval = interval_s
    elif isinstance(interval_s, str):
        try:
            raw_interval = int(interval_s)
        except ValueError:
            raw_interval = wake_mod.DEFAULT_INTERVAL_S
    interval = wake_mod._clamp_interval(raw_interval)
    age = (datetime.now(UTC) - stamped.astimezone(UTC)).total_seconds()
    return age > float(wake_mod.HEARTBEAT_STALE_MULTIPLIER * interval)


def _readiness(
    ready: bool, reason: str, stale: bool, command: str, pattern: str
) -> dict[str, Any]:
    """Build one continuation-readiness payload."""
    return {
        "continuation_ready": ready,
        "reason": reason,
        "heartbeat_stale": stale,
        "command": command,
        "pattern": pattern,
        "notify_pattern": pattern,
    }


@dataclass(frozen=True)
class _PidProbe:
    """Liveness and ownership for the wake loop pid."""

    alive: bool
    ownership_checked: bool
    owned: bool


def _probe_pid(
    wake_mod: Any,
    pid_alive: bool | None,
    pid_owned: bool | None = None,
) -> _PidProbe:
    """Resolve pid liveness. Reuse caller probes instead of reading the OS again.

    Passing ``pid_alive`` without ``pid_owned`` keeps the old contract: ownership
    was not checked, so a dead-or-unverified refusal is not invented here.
    """
    if pid_alive is not None:
        if pid_owned is None:
            return _PidProbe(alive=pid_alive, ownership_checked=False, owned=True)
        return _PidProbe(alive=pid_alive, ownership_checked=True, owned=bool(pid_owned))
    record = wake_mod._read_pid_record()
    if record is None:
        return _PidProbe(alive=False, ownership_checked=False, owned=True)
    pid = int(record["pid"])
    is_alive = bool(wake_mod._pid_alive(pid))
    if not is_alive:
        return _PidProbe(alive=False, ownership_checked=False, owned=True)
    owned = bool(wake_mod._pid_looks_owned(pid))
    return _PidProbe(alive=True, ownership_checked=True, owned=owned)


def _fill_emit_interval(
    config: Any, last_emit_at: object, interval_s: object
) -> tuple[object, object]:
    """Fill emit time and interval from wake.json when the caller omitted them."""
    if config is None:
        return last_emit_at, interval_s
    emit_at = config.get("last_emit_at") if last_emit_at is None else last_emit_at
    interval = config.get("interval_s") if interval_s is None else interval_s
    return emit_at, interval


def _blocked_readiness(
    *,
    is_armed: bool,
    probe: _PidProbe,
    command: str,
    pattern: str,
) -> dict[str, Any] | None:
    """Return a not-ready payload, or None when the loop is alive and owned."""
    if not is_armed:
        return _readiness(False, "not_armed", False, command, pattern)
    if not probe.alive:
        return _readiness(False, "pid_dead", False, command, pattern)
    if probe.ownership_checked and not probe.owned:
        return _readiness(False, "pid_unverified", False, command, pattern)
    return None


def _readiness_while_pursuing(
    wake_mod: Any,
    *,
    armed: bool | None,
    pid_alive: bool | None,
    pid_owned: bool | None,
    last_emit_at: object,
    interval_s: object,
    command: str,
    pattern: str,
) -> dict[str, Any]:
    """Verdict for an enabled, pursuing goal."""
    config = wake_mod._read_wake_config() if armed is None else None
    is_armed = (config is not None) if armed is None else armed
    probe = _probe_pid(wake_mod, pid_alive, pid_owned)
    emit_at, interval = _fill_emit_interval(config, last_emit_at, interval_s)
    blocked = _blocked_readiness(
        is_armed=bool(is_armed),
        probe=probe,
        command=command,
        pattern=pattern,
    )
    if blocked is not None:
        return blocked
    stale = _heartbeat_stale(
        armed=True,
        pid_alive=True,
        last_emit_at=emit_at,
        interval_s=interval,
    )
    reason = "heartbeat_stale" if stale else "ready"
    return _readiness(True, reason, stale, command, pattern)


def continuation_readiness(
    *,
    enabled: bool | None = None,
    armed: bool | None = None,
    pid_alive: bool | None = None,
    pid_owned: bool | None = None,
    goal_pursuing: bool | None = None,
    last_emit_at: object = None,
    interval_s: object = None,
) -> dict[str, Any]:
    """Single continuation-readiness verdict for status/doctor/agents.

    ``continuation_ready`` is false only while pursuing with wake enabled and
    the loop missing (not armed or PID dead). Heartbeat staleness is a warning
    only (ready stays true, ``reason`` may be ``heartbeat_stale``).
    """
    wake_mod = _wake_module()
    is_enabled = wake_mod.wake_enabled() if enabled is None else enabled
    command = wake_mod._wake_loop_command()
    pattern = wake_mod.NOTIFY_PATTERN
    if not is_enabled:
        return _readiness(True, "disabled", False, command, pattern)
    pursuing = wake_mod._goal_is_pursuing() if goal_pursuing is None else goal_pursuing
    if not pursuing:
        return _readiness(True, "not_pursuing", False, command, pattern)
    return _readiness_while_pursuing(
        wake_mod,
        armed=armed,
        pid_alive=pid_alive,
        pid_owned=pid_owned,
        last_emit_at=last_emit_at,
        interval_s=interval_s,
        command=command,
        pattern=pattern,
    )
