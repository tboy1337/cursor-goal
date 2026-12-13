"""manage status command."""

# pylint: disable=import-outside-toplevel

from __future__ import annotations

import sys
from typing import Any

from cursor_goal.doctor import _validation_mode, _wake_loop_shell_hint
from cursor_goal.goal_schema import advisory_budget_action
from cursor_goal.path_trust import refuse_if_data_dir_insecure
from cursor_goal.state import (
    BLOCK_STREAK_REQUIRED,
    INCOMPLETE_TREE_FINGERPRINT,
    CorruptGoalError,
    GoalLockTimeoutError,
    GoalState,
    compute_tree_fingerprint,
    has_audit_confirm_signal,
)
from cursor_goal.validation import is_broad_scope, redact_command, redact_secrets
from cursor_goal.wake import NOTIFY_PATTERN, wake_enabled


def _load_status_state() -> tuple[GoalState | None, int | None]:
    """Return ``(state, error_code)``. ``error_code`` is set when status must stop."""
    from cursor_goal import manage as manage_mod  # isort: skip

    try:
        return manage_mod.snapshot_goal(raise_corrupt=True), None
    except CorruptGoalError as exc:
        print(f"[goal] Error: {exc}", file=sys.stderr)
        print(
            "[goal] Fix or remove ~/.cursor-goal/data/goal.json "
            "(or CURSOR_GOAL_DATA), then retry. Corrupt files are renamed to "
            "goal.json.corrupt.<UTC>.",
            file=sys.stderr,
        )
        return None, 1
    except GoalLockTimeoutError as exc:
        print(f"[goal] Error: {exc}", file=sys.stderr)
        return None, 1


def _print_block_lines(state: GoalState) -> None:
    if state.block_streak:
        print(f"  Block streak: {state.block_streak} / {BLOCK_STREAK_REQUIRED}")
        if state.last_block_reason:
            print(
                "  Last block reason: "
                f"{redact_secrets(state.last_block_reason, max_chars=500)}"
            )
    if state.condition_updated_pending:
        print("  Condition updated: pending (next followup will note it)")


def _print_validation_lines(state: GoalState) -> None:
    print(f"  Validation mode: {_validation_mode(state)}")
    if state.workdir:
        print(f"  Workdir: {state.workdir}")
    if state.validation_command:
        print(f"  Validation: {redact_command(state.validation_command)}")
        if state.last_validation_exit_code is not None:
            print(f"  Last validation exit: {state.last_validation_exit_code}")


def _print_wake_service(state: GoalState, wake_info: dict[str, Any]) -> None:
    if state.native_continuation:
        print("  Wake service: skipped (native continuation)")
        print("  Continuation ready: true (native CreateGoal/UpdateGoal)")
        return
    if not wake_enabled():
        print("  Wake service: disabled (CURSOR_GOAL_WAKE=0)")
        return
    if wake_info.get("armed"):
        alive = "yes" if wake_info.get("pid_alive") else "no"
        print(
            f"  Wake service: armed gen={wake_info.get('token_prefix', '?')} "
            f"alive={alive} interval_s={wake_info.get('interval_s')}"
        )
        return
    print("  Wake service: not armed")


def _wake_pattern(wake_info: dict[str, Any]) -> tuple[str, str]:
    hint = str(wake_info.get("command") or _wake_loop_shell_hint())
    pattern = str(
        wake_info.get("notify_pattern") or wake_info.get("pattern") or NOTIFY_PATTERN
    )
    return hint, pattern


def _print_continuation(state: GoalState, wake_info: dict[str, Any]) -> bool:
    """Print continuation lines. Return True when pursuing work is not ready."""
    wake_gate = wake_enabled() and not state.native_continuation
    ready = bool(wake_info.get("continuation_ready"))
    reason = str(wake_info.get("continuation_reason") or "")
    if not state.native_continuation:
        print(f"  Continuation ready: {str(ready).lower()} ({reason})")
    if wake_gate and wake_info.get("heartbeat_stale"):
        print(
            "  Warning: wake heartbeat_stale — loop PID is alive but "
            "last_emit_at is older than 2× interval; restart wake loop if stalled"
        )
    display_active = state.active and state.status == "pursuing"
    if display_active and wake_gate and not ready:
        hint, pattern = _wake_pattern(wake_info)
        if reason == "not_armed" or not wake_info.get("armed"):
            print(
                "  ACTION REQUIRED: wake not armed while pursuing — start background "
                f"Shell `{hint}` with notify_on_output matching {pattern}, "
                "then confirm `wake status` shows continuation_ready=true"
            )
        else:
            print(
                "  ACTION REQUIRED: wake loop not alive — start background Shell "
                f"`{hint}` with notify_on_output matching {pattern}, "
                "then confirm continuation_ready=true / pid_alive=true"
            )
        return True
    return False


def _print_advisory_budget(state: GoalState) -> None:
    message = advisory_budget_action(state)
    if message is None:
        return
    print(f"  {message}")


def _print_incomplete_tree(state: GoalState) -> None:
    workdir = state.workdir.strip() or None
    current = compute_tree_fingerprint(cwd=workdir)
    if current != INCOMPLETE_TREE_FINGERPRINT:
        return
    print(
        "  Warning: tree fingerprint is incomplete. "
        "Use a git work tree or a smaller directory before CLEAR can stick."
    )


def _print_verdicts(state: GoalState) -> None:
    if state.last_reason:
        print(f"  Last evaluation: {redact_secrets(state.last_reason, max_chars=500)}")
    if state.last_eval_verdict:
        print(f"  Last verdict: {state.last_eval_verdict}")
    if state.last_audit_verdict:
        print(f"  Last audit: {state.last_audit_verdict}")
    if is_broad_scope(state.condition, state.validation_command):
        print("  Audit scope: broad (confirm-pass required)")
        confirm_line = "CLEAR" if has_audit_confirm_signal() else "missing"
        print(f"  Confirm audit: {confirm_line}")
        return
    print("  Audit scope: narrow")


def cmd_status(_argv: list[str]) -> int:
    from cursor_goal import manage as manage_mod  # isort: skip

    insecure = refuse_if_data_dir_insecure()
    if insecure is not None:
        print(insecure, file=sys.stderr)
        return 1
    state, error_code = _load_status_state()
    if error_code is not None:
        return error_code
    if state is None:
        print("[goal] No active goal.")
        return 0
    display_active = state.active and state.status == "pursuing"
    wake_info = manage_mod.wake_status_info()
    print("[goal] Status Report")
    print(f"  Active: {str(display_active).lower()}")
    print(f"  Status: {state.status}")
    print(f"  Condition: {redact_secrets(state.condition, max_chars=None)}")
    _print_block_lines(state)
    print(f"  Progress: {state.turns_used} / {state.turn_budget} turns")
    print(f"  Wake ticks: {state.wake_ticks} / {state.wake_budget}")
    print(f"  Schema: {state.schema_version}")
    print(f"  Native continuation: {str(state.native_continuation).lower()}")
    print(f"  Shell ok: {str(state.shell_ok).lower()}")
    _print_validation_lines(state)
    _print_advisory_budget(state)
    _print_incomplete_tree(state)
    _print_wake_service(state, wake_info)
    not_ready = _print_continuation(state, wake_info)
    _print_verdicts(state)
    print(f"  Created: {state.created_at}")
    if not_ready:
        return 1
    return 0
