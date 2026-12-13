"""Goal wake watchdog: race-immune continuation via shell notify sentinels.

Cursor's stop-hook stdout capture can drop ``followup_message``. This module
arms a background loop that emits ``AGENT_GOAL_WAKE FOLLOWUP_REQUIRED …``
while a goal is ``pursuing``. Agents start ``wake loop`` with
``notify_on_output`` matching ``NOTIFY_PATTERN`` (``^AGENT_GOAL_WAKE
FOLLOWUP_REQUIRED pursuing spawn_goal-auditor``) so Cursor's matched text
includes the required follow-up. The ``AGENT_GOAL_WAKE`` prefix is kept so
older loops still match if they used the shorter pattern.

Ownership uses a generation token shared by ``wake.json`` and ``wake.pid`` so
restarts cannot leave orphan loops or clear a newer loop's PID file. PID-file
ownership / kill mechanics live in :mod:`cursor_goal.wake_process`; the
handful this module calls directly are re-exported here for existing
``from cursor_goal.wake import ...`` callers, but process-ownership probes
this module never calls itself (e.g. ``_read_pid``, ``read_orphan_wake``,
``_unix_pid_looks_owned``) are not re-exported — import
:mod:`cursor_goal.wake_process` directly for those.
"""

# pylint: disable=unused-import

from __future__ import annotations

import json
import os
import secrets
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cursor_goal.bounded_io import read_text_capped
from cursor_goal.logging_config import get_logger
from cursor_goal.paths import wake_loop_invocation
from cursor_goal.state import (
    GoalState,
    atomic_write_text,
    budgets_exhausted,
    data_dir,
    goal_lock,
    mutate_goal,
)
from cursor_goal.state import now_iso as _now_iso
from cursor_goal.state import (
    refuse_if_acl_harden_failed,
    refuse_if_data_dir_insecure,
    snapshot_goal,
    take_condition_updated_pending,
)
from cursor_goal.validation import (
    BUDGET_WRAPUP_RULE,
    NO_AGENT_PAUSE_RULE,
    condition_prompt_block,
    is_broad_scope,
)
from cursor_goal.wake_config import (
    _aware_utc,
    _install_loop_stop_signals,
    _loop_acl_ok,
    _request_loop_stop,
)
from cursor_goal.wake_process import (  # noqa: F401 — re-exports for callers
    _clear_pid,
    _kill_pid,
    _pid_alive,
    _pid_looks_owned,
    _read_pid_record,
    _write_pid_record,
    clear_orphan_wake,
    mark_orphan_wake,
    wake_pid_path,
)
from cursor_goal.wake_readiness import _heartbeat_stale, continuation_readiness

logger = get_logger("cursor_goal.wake")

WAKE_JSON_NAME = "wake.json"
SENTINEL_PREFIX = "AGENT_GOAL_WAKE"
# Tokens after the prefix are part of notify_on_output matched text so Cursor's
# "if no follow-ups needed" wrapper cannot hide the required follow-up.
WAKE_FOLLOWUP_MARK = "FOLLOWUP_REQUIRED pursuing spawn_goal-auditor"
NOTIFY_PATTERN = f"^{SENTINEL_PREFIX} {WAKE_FOLLOWUP_MARK}"
GOAL_WAKE_REQUIRED_PREFIX = "GOAL_WAKE_REQUIRED"
DEFAULT_INTERVAL_S = 15
MIN_INTERVAL_S = 5
MAX_INTERVAL_S = 600
SLEEP_SLICE_S = 0.5
HEARTBEAT_STALE_MULTIPLIER = 2


def wake_enabled() -> bool:
    """Return False when CURSOR_GOAL_WAKE disables the watchdog."""
    raw = os.environ.get("CURSOR_GOAL_WAKE", "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _interval_seconds(raw: object) -> int:
    """Clamp a wake interval. Corrupt values use the default."""
    if isinstance(raw, str):
        try:
            parsed = int(raw)
        except ValueError:
            logger.warning("Corrupt wake interval_s=%r; using default", raw)
            return _clamp_interval(DEFAULT_INTERVAL_S)
        return _clamp_interval(parsed)
    if isinstance(raw, bool) or not isinstance(raw, int):
        if raw is not None:
            logger.warning("Corrupt wake interval_s=%r; using default", raw)
        return _clamp_interval(DEFAULT_INTERVAL_S)
    return _clamp_interval(raw)


def _interval_from_env_or(default: int) -> int:
    raw = os.environ.get("CURSOR_GOAL_WAKE_INTERVAL_S")
    if raw is None or raw == "":
        return _clamp_interval(default)
    try:
        value = int(raw)
    except ValueError:
        logger.warning(
            "Invalid CURSOR_GOAL_WAKE_INTERVAL_S=%r; using %s",
            raw,
            default,
        )
        return _clamp_interval(default)
    return _clamp_interval(value)


def _refuse_if_data_dir_unsafe() -> str | None:
    """Combined insecure-dir / Windows-ACL-harden-failure gate.

    Every mutating wake entry point (``arm``, ``tick``, ``run_loop``) needs
    both checks before touching the data dir; keep the two-step preamble in
    one place instead of repeating it at each call site.
    """
    insecure = refuse_if_data_dir_insecure()
    if insecure is not None:
        return insecure
    return refuse_if_acl_harden_failed()


def _clamp_interval(value: int) -> int:
    if value < MIN_INTERVAL_S:
        logger.warning(
            "Wake interval %s below min %s; clamping",
            value,
            MIN_INTERVAL_S,
        )
        return MIN_INTERVAL_S
    if value > MAX_INTERVAL_S:
        logger.warning(
            "Wake interval %s exceeds max %s; clamping",
            value,
            MAX_INTERVAL_S,
        )
        return MAX_INTERVAL_S
    return value


def wake_json_path() -> Path:
    return data_dir() / WAKE_JSON_NAME


def _atomic_write_text(path: Path, text: str) -> None:
    """Write text via temp file + replace; apply private mode bits."""
    atomic_write_text(path, text)


def _read_wake_config() -> dict[str, Any] | None:
    path = wake_json_path()
    if not path.is_file():
        return None
    try:
        # utf-8-sig tolerates a BOM (e.g. from a Windows editor).
        data = json.loads(read_text_capped(path))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Could not read %s: %s", path, exc)
        return None
    if not isinstance(data, dict):
        return None
    return data


def _write_wake_config(config: dict[str, Any]) -> None:
    _atomic_write_text(
        wake_json_path(),
        json.dumps(config, indent=2, ensure_ascii=False) + "\n",
    )


def _kill_existing_loop() -> None:
    """Stop any previously recorded wake loop before taking ownership."""
    record = _read_pid_record()
    if record is None:
        return
    pid = int(record["pid"])
    token = str(record.get("token") or "")
    if pid == os.getpid():
        return
    if not token:
        # Defense in depth: _read_pid_record clears tokenless files.
        logger.warning(
            "Unexpected tokenless wake.pid for pid=%s; clearing without kill",
            pid,
        )
        if _pid_alive(pid):
            mark_orphan_wake(
                pid,
                "tokenless wake.pid while pid still alive; kill refused "
                "(token required)",
            )
        _clear_pid(only_if_pid=pid)
        return
    _kill_pid(pid, token=token)
    # Ownership-guarded: a new loop may have already replaced this record
    # between the read above and this clear (start-of-loop race).
    _clear_pid(only_if_pid=pid, only_if_token=token)
    clear_orphan_wake()


def _goal_is_pursuing() -> bool:
    state = snapshot_goal()
    if state is None:
        return False
    return bool(state.active and state.status == "pursuing")


def _followup_prompt() -> str:
    state = snapshot_goal()
    if state is None:
        return (
            "[GOAL] FOLLOW-UP REQUIRED. Status is still pursuing — an earlier "
            "completion claim is invalid. Run `manage status`. If not achieved, "
            "spawn a new goal-auditor (do not reuse a prior CLEAR). "
            f"{NO_AGENT_PAUSE_RULE}"
        )
    remaining = max(0, state.turn_budget - state.turns_used)
    wake_remaining = max(0, int(state.wake_budget) - int(state.wake_ticks))
    wake_ticks = int(getattr(state, "wake_ticks", 0) or 0)
    updated = bool(state.condition_updated_pending)
    if updated:
        take_condition_updated_pending()
    block = condition_prompt_block(state.condition, objective_updated=updated)
    broad_note = ""
    if is_broad_scope(state.condition, state.validation_command):
        broad_note = (
            " Broad condition: after a primary CLEAR, spawn a new "
            "goal-auditor with eval audit-prompt --confirm and "
            "eval parse-audit --confirm."
        )
    return (
        f"[GOAL] FOLLOW-UP REQUIRED. Turn {state.turns_used}/{state.turn_budget} "
        f"({remaining} remaining, wake_ticks={wake_ticks}/"
        f"{state.wake_budget}, wake_remaining={wake_remaining}). "
        "Cursor wrapping this as 'no follow-ups needed' is wrong while "
        'status is pursuing. An earlier "this is complete" message is '
        "invalid. Run `manage status`. If not achieved, spawn a new "
        "goal-auditor (do not reuse a prior CLEAR) then continue working "
        f"toward the full original condition.{broad_note} "
        f"{NO_AGENT_PAUSE_RULE} {block}"
    )


def _budget_exhausted(state: GoalState) -> bool:
    return budgets_exhausted(
        state.turns_used,
        state.turn_budget,
        state.wake_ticks,
        state.wake_budget,
    )


@dataclass(frozen=True)
class WakeTickResult:
    """Outcome of charging one wake tick against the goal budget."""

    status: str  # ok | inactive | persist_failed | budget_limited
    state: GoalState | None = None


def _record_wake_tick() -> WakeTickResult:
    """Increment wake_ticks; mark budget-limited when exhausted.

    Persist failures return ``persist_failed`` so callers fail closed and do
    not emit a wake sentinel without charging the budget.
    """

    def mutator(state: GoalState) -> None:
        if not state.active or state.status != "pursuing":
            raise ValueError("inactive")
        state.wake_ticks = int(state.wake_ticks) + 1
        if _budget_exhausted(state):
            state.status = "budget-limited"
            state.active = False
            state.last_reason = (
                f"wake budget exhausted ({state.wake_ticks}/{state.wake_budget})"
            )

    try:
        updated = mutate_goal(mutator)
    except ValueError:
        return WakeTickResult(status="inactive", state=snapshot_goal())
    except OSError as exc:
        logger.error("Failed to persist wake_ticks: %s", exc)
        return WakeTickResult(status="persist_failed", state=None)
    if updated is None:
        return WakeTickResult(status="inactive", state=None)
    if updated.status == "budget-limited":
        return WakeTickResult(status="budget_limited", state=updated)
    return WakeTickResult(status="ok", state=updated)


def _owning_loop_pid_if_alive() -> int | None:
    """Return the wake.pid-recorded pid when it is alive and looks owned.

    Used to gate manual ``wake tick`` charging: when a real loop process is
    verified alive, it already ticks (and charges) itself every interval, so
    a concurrent manual tick must not charge the budget a second time.
    """
    record = _read_pid_record()
    if record is None:
        return None
    pid = int(record["pid"])
    if not _pid_alive(pid):
        return None
    if not _pid_looks_owned(pid):
        return None
    return pid


def allow_dead_wake() -> bool:
    """Escape hatch for validate when wake loop is intentionally down."""
    raw = os.environ.get("CURSOR_GOAL_ALLOW_DEAD_WAKE", "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def require_wake_strict() -> bool:
    """CURSOR_GOAL_REQUIRE_WAKE=1 restores the pre-4.0 hard-refusal behavior.

    Cursor documents the ``stop`` (and ``subagentStop``) hooks as the
    continuation contract; ``wake`` is an undocumented, best-effort
    background-shell watchdog. Hard-refusing ``eval`` commands whenever the
    watchdog was not verified alive made the documented path look like a
    fallback for the undocumented one, and was the single biggest onboarding
    blocker. Set this to restore the old strict behavior.
    """
    raw = os.environ.get("CURSOR_GOAL_REQUIRE_WAKE", "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _wake_dead_reason() -> tuple[str, str, str] | None:
    """Return (reason, hint, pattern) when pursuing without a live wake loop."""
    if not wake_enabled() or allow_dead_wake():
        return None
    state = snapshot_goal()
    if state is None or not state.active or state.status != "pursuing":
        return None
    if state.native_continuation:
        logger.debug("wake dead check skipped (native continuation)")
        return None
    readiness = continuation_readiness(goal_pursuing=True)
    if readiness.get("continuation_ready"):
        return None
    reason = str(readiness.get("reason") or "pid_dead")
    hint = str(readiness.get("command") or _wake_loop_command())
    pattern = str(readiness.get("pattern") or NOTIFY_PATTERN)
    return reason, hint, pattern


def _wake_dead_detail(reason: str, hint: str, pattern: str) -> str:
    if reason == "not_armed":
        return (
            "wake not armed while pursuing (continuation_ready=false "
            f"reason=not_armed). Arm and start: `{hint}` with notify_on_output "
            f"matching {pattern}."
        )
    return (
        "wake loop not alive while pursuing (continuation_ready=false "
        f"reason={reason}). Start background Shell: `{hint}` with "
        f"notify_on_output matching {pattern}, then confirm wake status "
        "continuation_ready=true / pid_alive=true."
    )


def refuse_if_wake_dead() -> str | None:
    """Return a hard-error message, but only when ``CURSOR_GOAL_REQUIRE_WAKE=1``.

    Wake is a best-effort watchdog, not a requirement, so the default is to
    warn (see :func:`wake_dead_warning`) rather than block. Escape a strict
    refusal with ``CURSOR_GOAL_ALLOW_DEAD_WAKE=1`` or disable wake entirely
    via ``CURSOR_GOAL_WAKE=0``.
    """
    if not require_wake_strict():
        return None
    found = _wake_dead_reason()
    if found is None:
        return None
    reason, hint, pattern = found
    return (
        f"[goal] Error: {_wake_dead_detail(reason, hint, pattern)} "
        "Or set CURSOR_GOAL_ALLOW_DEAD_WAKE=1 to override, or unset "
        "CURSOR_GOAL_REQUIRE_WAKE for the default (non-blocking) behavior."
    )


def wake_dead_warning() -> str | None:
    """Loud, non-blocking warning when pursuing without a live wake loop.

    This is the default: callers should print this to stderr and continue.
    The documented ``stop``/``subagentStop`` hooks remain the primary
    continuation path even when wake is not verified alive.
    """
    found = _wake_dead_reason()
    if found is None:
        return None
    reason, hint, pattern = found
    return (
        f"[goal] Warning: {_wake_dead_detail(reason, hint, pattern)} "
        "Continuing without a verified wake loop relies on the stop hook "
        "alone for cross-turn continuation; start the loop above if you want "
        "the race-immune fallback too. Set CURSOR_GOAL_REQUIRE_WAKE=1 to make "
        "this a hard error instead."
    )


_NUDGE_SOURCES = ("stop", "wake", "subagent_stop")


def record_agent_nudge(*, source: str = "wake") -> None:
    """Stamp last_nudge_at / last_nudge_source for wake→wake coalesce.

    Only ``source=\"wake\"`` suppresses a subsequent wake tick. Stop and
    subagentStop stamps (``source=\"stop\"``/``\"subagent_stop\"``) are
    diagnostics only so a dropped followup cannot delay the race-immune wake
    path for a full interval.
    """
    nudge_source = source if source in _NUDGE_SOURCES else "wake"
    with goal_lock():
        config = _read_wake_config()
        if config is None:
            return
        config["last_nudge_at"] = _now_iso()
        config["last_nudge_source"] = nudge_source
        try:
            _write_wake_config(config)
        except OSError as exc:
            logger.debug("Could not update last_nudge_at: %s", exc)


def _nudge_within_coalesce_window(config: dict[str, Any] | None) -> bool:
    """Return True when a recent *wake* nudge should suppress this wake emit.

    Stop-originated stamps never coalesce. Missing ``last_nudge_source`` is
    treated as ``wake`` for older wake.json files written before sourcing.
    """
    if config is None:
        return False
    raw_source = config.get("last_nudge_source")
    if raw_source is None:
        nudge_source = "wake"
    elif isinstance(raw_source, str) and raw_source in _NUDGE_SOURCES:
        nudge_source = raw_source
    else:
        return False
    if nudge_source != "wake":
        return False
    raw = config.get("last_nudge_at")
    if not raw or not isinstance(raw, str):
        return False
    stamped = _aware_utc(raw)
    if stamped is None:
        return False
    interval = _interval_seconds(config.get("interval_s"))
    age = (datetime.now(UTC) - stamped).total_seconds()
    if age < 0:
        logger.info("Wake coalesce ignored future last_nudge_at")
        return False
    return age < float(interval)


def emit_wake_line(prompt: str | None = None) -> None:
    """Print one notify_on_output sentinel line to stdout."""
    text = prompt if prompt is not None else _followup_prompt()
    payload = json.dumps({"prompt": text}, ensure_ascii=False)
    sys.stdout.write(f"{SENTINEL_PREFIX} {WAKE_FOLLOWUP_MARK} {payload}\n")
    sys.stdout.flush()
    _touch_last_emit()


def _touch_last_emit() -> None:
    """Record last_emit_at and wake-sourced nudge stamp on wake.json when armed."""
    with goal_lock():
        config = _read_wake_config()
        if config is None:
            return
        now = _now_iso()
        config["last_emit_at"] = now
        config["last_nudge_at"] = now
        config["last_nudge_source"] = "wake"
        try:
            _write_wake_config(config)
        except OSError as exc:
            logger.debug("Could not update wake last_emit_at: %s", exc)


def arm(*, interval: int | None = None, pid: int | None = None) -> dict[str, Any]:
    """Write wake.json. When *pid* is set, write wake.pid in the same lock."""
    if not wake_enabled():
        logger.info("Wake arm skipped (CURSOR_GOAL_WAKE disabled)")
        return {}
    unsafe = _refuse_if_data_dir_unsafe()
    if unsafe is not None:
        raise OSError(unsafe)
    if interval is not None:
        seconds = _clamp_interval(interval)
    else:
        seconds = _interval_from_env_or(DEFAULT_INTERVAL_S)
    token = secrets.token_hex(8)
    config: dict[str, Any] = {
        "armed_at": _now_iso(),
        "interval_s": seconds,
        "sentinel": SENTINEL_PREFIX,
        "notify_pattern": NOTIFY_PATTERN,
        "token": token,
    }
    with goal_lock():
        _write_wake_config(config)
        if pid is not None:
            _write_pid_record(pid, token)
    logger.info("Wake armed interval_s=%s token=%s", seconds, token[:8])
    return config


def disarm(*, kill_loop: bool = True) -> bool:
    """Remove wake state; optionally signal the loop process. Returns True if armed."""
    insecure = _refuse_if_data_dir_unsafe()
    if insecure is not None:
        raise OSError(insecure)
    with goal_lock():
        existed = wake_json_path().is_file() or wake_pid_path().is_file()
        # Clear config first so a running loop exits on next slice check.
        try:
            wake_json_path().unlink(missing_ok=True)
        except OSError as exc:
            logger.debug("Could not remove wake.json: %s", exc)
        # Ownership-guarded: only remove wake.pid if it still names *this*
        # record. Without the guard, a `wake tick`/disarm from a different
        # process could delete a still-live loop's PID file and make
        # continuation_readiness falsely report pid_dead.
        record = _read_pid_record()
        if not kill_loop and record is not None:
            _clear_pid(
                only_if_pid=int(record["pid"]),
                only_if_token=str(record.get("token") or "") or None,
            )
    if kill_loop and record is not None:
        pid = int(record["pid"])
        token = str(record.get("token") or "") or None
        _kill_pid(pid, token=token)
        with goal_lock():
            # Re-guard: a new loop may have taken ownership while we killed
            # the old one (start-of-loop race).
            _clear_pid(only_if_pid=pid, only_if_token=token)
    if existed:
        logger.info("Wake disarmed")
    return existed


def _emit_budget_limited_tick(result: WakeTickResult) -> int:
    """Emit the wake-budget-exhausted sentinel and disarm. 0 unless state missing."""
    state = result.state
    if state is None:
        logger.error("Wake tick: budget_limited result missing state; refusing emit")
        return 1
    block = condition_prompt_block(state.condition)
    emit_wake_line(
        f"[GOAL BUDGET] Wake tick limit ({state.wake_budget}) reached. "
        f"{BUDGET_WRAPUP_RULE} {block}"
    )
    disarm(kill_loop=True)
    return 0


def tick() -> int:  # pylint: disable=too-many-return-statements
    """Emit a wake sentinel if pursuing; auto-disarm when inactive. Exit 0."""
    if not wake_enabled():
        return 0
    unsafe = _refuse_if_data_dir_unsafe()
    if unsafe is not None:
        logger.warning("Wake tick refused: %s", unsafe)
        return 1
    config = _read_wake_config()
    if config is None:
        if not _goal_is_pursuing():
            return 0
        # Fail closed: never emit without an armed config + charged tick.
        logger.warning("Wake tick: goal pursuing but wake not armed; refusing emit")
        return 1

    if not _goal_is_pursuing():
        logger.info("Wake tick: goal not pursuing; disarming")
        disarm(kill_loop=False)
        return 0

    if _nudge_within_coalesce_window(config):
        logger.info(
            "Wake tick coalesced (recent wake nudge within interval_s=%s)",
            config.get("interval_s"),
        )
        return 0

    owner_pid = _owning_loop_pid_if_alive()
    if owner_pid is not None and owner_pid != os.getpid():
        # A live, verified-owned loop already ticks itself every interval.
        # Charging wake_ticks here too would burn the budget at 2x for no
        # benefit, since the loop's own tick already covers this interval.
        logger.info(
            "Wake tick skipped: owning loop pid=%s is alive; it will tick itself",
            owner_pid,
        )
        return 0

    result = _record_wake_tick()
    if result.status == "persist_failed":
        logger.error("Wake tick: failed to persist wake_ticks; refusing emit")
        return 1
    if result.status == "inactive":
        logger.info("Wake tick: goal not pursuing after tick attempt; disarming")
        disarm(kill_loop=False)
        return 0
    if result.status == "budget_limited":
        return _emit_budget_limited_tick(result)

    emit_wake_line()
    return 0


def _wake_loop_command() -> str:
    """Best-effort Shell command string for starting the wake loop."""
    try:
        return wake_loop_invocation()
    except ValueError as exc:
        logger.warning("Could not resolve wake loop command: %s", exc)
        return "<unresolved-skill>/scripts/run_goal.py wake loop"


def wake_required_event(config: dict[str, Any]) -> dict[str, Any]:
    """Payload for the ``GOAL_WAKE_REQUIRED`` machine-readable create/resume line."""
    pattern = str(config.get("notify_pattern") or NOTIFY_PATTERN)
    return {
        "command": _wake_loop_command(),
        "pattern": pattern,
        "notify_pattern": pattern,
        "interval_s": config.get("interval_s"),
    }


def format_wake_required_line(config: dict[str, Any]) -> str:
    """One stdout line agents can parse after successful arm."""
    payload = json.dumps(wake_required_event(config), ensure_ascii=False)
    return f"{GOAL_WAKE_REQUIRED_PREFIX} {payload}"


def _record_pid(record: dict[str, Any] | None) -> int | None:
    """Return the integer pid from a wake.pid record."""
    if record is None:
        return None
    return int(record["pid"])


def _status_token(record: dict[str, Any] | None, config: dict[str, Any] | None) -> str:
    """Prefer the pid-file token, then the wake.json token."""
    if record is not None:
        token = str(record.get("token") or "")
        if token:
            return token
    if config is None:
        return ""
    return str(config.get("token") or "")


def _config_value(config: dict[str, Any] | None, key: str) -> Any:
    """Return a wake.json field, or None when config is absent."""
    if config is None:
        return None
    return config.get(key)


def _wake_ticks_remaining(state: GoalState | None) -> int | None:
    """Return wake budget still available, or None when no goal is loaded."""
    if state is None:
        return None
    return max(0, int(state.wake_budget) - int(state.wake_ticks))


def _status_pid_flags(pid: int | None) -> tuple[bool, bool]:
    """Return ``(pid_alive, pid_owned)`` for a wake loop pid."""
    if pid is None:
        return False, False
    alive = _pid_alive(pid)
    if not alive:
        return False, False
    return True, _pid_looks_owned(pid)


def _masked_wake_config(
    config: dict[str, Any] | None, token: str
) -> dict[str, Any] | None:
    """Return wake.json with the generation token reduced to a prefix."""
    if config is None:
        return None
    preview = (token[:8] + "…") if token else None
    return {**config, "token": preview}


def _token_preview(token: str) -> str | None:
    """Return the status-JSON token prefix, including the ellipsis."""
    if not token:
        return None
    return token[:8] + "…"


def _token_prefix(token: str) -> str | None:
    """Return the bare token prefix shown in status JSON."""
    if not token:
        return None
    return token[:8]


def _state_field(state: GoalState | None, name: str) -> Any:
    """Return a goal field, or None when no goal is loaded."""
    if state is None:
        return None
    return getattr(state, name)


def status_report() -> dict[str, Any]:
    """Return wake status as a JSON-serializable dict."""
    config = _read_wake_config()
    record = _read_pid_record()
    pid = _record_pid(record)
    token = _status_token(record, config)
    state = snapshot_goal()
    pid_alive, pid_owned = _status_pid_flags(pid)
    pursuing = _goal_is_pursuing()
    interval_s = _config_value(config, "interval_s")
    last_emit_at = _config_value(config, "last_emit_at")
    # Pass the probe this function already made. A second probe would spawn
    # another PowerShell or /proc read for the same pid.
    readiness = continuation_readiness(
        enabled=wake_enabled(),
        armed=config is not None,
        pid_alive=pid_alive,
        pid_owned=pid_owned,
        goal_pursuing=pursuing,
        last_emit_at=last_emit_at,
        interval_s=interval_s,
    )
    # Do not expose full generation token in status JSON (prefix only).
    return {
        "enabled": wake_enabled(),
        "armed": config is not None,
        "config": _masked_wake_config(config, token),
        "pid": pid,
        "token": _token_preview(token),
        "token_prefix": _token_prefix(token),
        "pid_alive": pid_alive,
        "pid_owned": pid_owned,
        "goal_pursuing": pursuing,
        "interval_s": interval_s,
        "last_emit_at": last_emit_at,
        "wake_ticks": _state_field(state, "wake_ticks"),
        "wake_budget": _state_field(state, "wake_budget"),
        "wake_remaining": _wake_ticks_remaining(state),
        "sentinel": SENTINEL_PREFIX,
        "notify_pattern": NOTIFY_PATTERN,
        "pattern": NOTIFY_PATTERN,
        "command": readiness["command"],
        "continuation_ready": readiness["continuation_ready"],
        "continuation_reason": readiness["reason"],
        "heartbeat_stale": readiness["heartbeat_stale"],
    }


def status_info() -> dict[str, Any]:
    """Compact wake health for manage status/doctor."""
    report = status_report()
    return {
        "armed": bool(report.get("armed")),
        "pid_alive": bool(report.get("pid_alive")),
        "pid_owned": bool(report.get("pid_owned")),
        "interval_s": report.get("interval_s"),
        "token_prefix": report.get("token_prefix"),
        "last_emit_at": report.get("last_emit_at"),
        "wake_remaining": report.get("wake_remaining"),
        "enabled": bool(report.get("enabled")),
        "command": report.get("command"),
        "notify_pattern": report.get("notify_pattern"),
        "pattern": report.get("pattern") or report.get("notify_pattern"),
        "continuation_ready": bool(report.get("continuation_ready")),
        "continuation_reason": report.get("continuation_reason"),
        "heartbeat_stale": bool(report.get("heartbeat_stale")),
    }


def _interruptible_sleep(seconds: float, token: str) -> bool:
    """Sleep in slices; return False if config cleared or token mismatch."""
    deadline = time.monotonic() + max(0.0, seconds)
    while time.monotonic() < deadline:
        config = _read_wake_config()
        if config is None:
            return False
        if str(config.get("token") or "") != token:
            logger.info("Wake loop: token mismatch; exiting")
            return False
        remaining = deadline - time.monotonic()
        time.sleep(min(SLEEP_SLICE_S, max(0.0, remaining)))
    return True


def _emit_budget_limited_loop_step(result: WakeTickResult) -> int:
    """Emit the wake-budget-exhausted sentinel from ``run_loop``'s tick check.

    Always ends the loop; returns the exit code ``run_loop`` should return.
    """
    state = result.state
    if state is None:
        logger.error("Wake loop: budget_limited result missing state; exiting")
        print(
            "[goal] Wake loop: budget_limited result missing state; exiting.",
            file=sys.stderr,
        )
        return 1
    block = condition_prompt_block(state.condition)
    emit_wake_line(
        f"[GOAL BUDGET] Wake tick limit ({state.wake_budget}) reached. "
        f"{BUDGET_WRAPUP_RULE} {block}"
    )
    disarm(kill_loop=False)
    return 0


def _wake_loop_tick_outcome(token: str) -> int | None:
    """Check config/pursuing state and charge one wake tick for ``run_loop``.

    Returns an exit code when the loop should stop, or ``None`` to continue
    (the caller still needs to emit the sentinel and sleep).
    """
    if _read_wake_config() is None:
        logger.info("Wake loop: config cleared; exiting")
        return 0
    cfg = _read_wake_config()
    if cfg is None or str(cfg.get("token") or "") != token:
        logger.info("Wake loop: token/config gone; exiting")
        return 0
    if not _goal_is_pursuing():
        logger.info("Wake loop: goal not pursuing; exiting")
        disarm(kill_loop=False)
        return 0

    result = _record_wake_tick()
    if result.status == "persist_failed":
        logger.error("Wake loop: failed to persist wake_ticks; exiting without emit")
        print(
            "[goal] Wake loop: failed to persist wake_ticks; exiting.",
            file=sys.stderr,
        )
        return 1
    if result.status == "inactive":
        logger.info("Wake loop: goal not pursuing after tick; exiting")
        disarm(kill_loop=False)
        return 0
    if result.status == "budget_limited":
        return _emit_budget_limited_loop_step(result)
    return None


def run_loop(*, interval: int | None = None) -> int:
    """Block: emit immediately, then sleep/tick until disarmed or not pursuing."""
    if not wake_enabled():
        print("[goal] Wake disabled (CURSOR_GOAL_WAKE=0).", file=sys.stderr)
        return 0
    unsafe = _refuse_if_data_dir_unsafe()
    if unsafe is not None:
        print(unsafe, file=sys.stderr)
        return 1

    if not _loop_acl_ok():
        return 1
    _install_loop_stop_signals()

    _kill_existing_loop()
    my_pid = os.getpid()
    config = arm(interval=interval, pid=my_pid)
    if not config:
        return 0

    seconds = _interval_seconds(config.get("interval_s"))
    token = str(config["token"])
    logger.info(
        "Wake loop started pid=%s interval_s=%s token=%s",
        my_pid,
        seconds,
        token[:8],
    )
    print(
        f"[goal] Wake loop running (pid={my_pid}, every {seconds}s). "
        f"Notify pattern: {NOTIFY_PATTERN}",
        file=sys.stderr,
    )

    try:
        while True:
            outcome = _wake_loop_tick_outcome(token)
            if outcome is not None:
                return outcome
            emit_wake_line()
            if not _interruptible_sleep(float(seconds), token):
                break
    except KeyboardInterrupt:
        print("[goal] Wake loop interrupted.", file=sys.stderr)
    finally:
        _clear_pid(only_if_pid=my_pid, only_if_token=token)
    return 0


def _parse_interval_flag(argv: list[str]) -> tuple[int | None, list[str]]:
    """Extract --interval N from argv; return (interval_or_None, remaining)."""
    interval: int | None = None
    rest: list[str] = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--interval":
            if i + 1 >= len(argv):
                raise ValueError("--interval requires a value")
            try:
                interval = int(argv[i + 1])
            except ValueError as exc:
                raise ValueError(
                    f"--interval must be an integer, got {argv[i + 1]!r}"
                ) from exc
            i += 2
        else:
            rest.append(arg)
            i += 1
    return interval, rest


def cmd_wake(argv: list[str]) -> int:
    """CLI: wake arm|tick|disarm|status|loop.

    Dispatch lives in :mod:`cursor_goal.wake_cli`, imported here so this
    module stays within the line limit and tests can still monkeypatch
    ``cursor_goal.wake`` before the command runs.
    """
    # Deferred: wake_cli imports this module, so the import cannot be at top.
    from cursor_goal.wake_cli import (  # isort: skip  # pylint: disable=import-outside-toplevel
        cmd_wake as _dispatch_wake,
    )

    return _dispatch_wake(argv)


def _print_help() -> None:
    print("Usage: cursor-goal wake <command> [args...]")
    print(
        f"  arm [--interval N]   Write wake.json "
        f"(default interval {DEFAULT_INTERVAL_S}s)"
    )
    print("  tick                 Emit AGENT_GOAL_WAKE if goal is pursuing")
    print("  disarm               Stop loop (if any) and clear wake state")
    print("  status               Print wake status JSON")
    print("  loop [--interval N]  Run sleep/tick until disarmed or not pursuing")
