"""User-facing rejection text for ``manage done``."""

from __future__ import annotations

import sys
from collections.abc import Callable

from cursor_goal.state import GoalState


def _done_missing(_state: GoalState | None) -> None:
    print("[goal] No active goal to mark done.")


def _done_not_pursuing(state: GoalState | None) -> None:
    print(
        "[goal] REJECTED: Goal is not pursuing "
        f"(status={state.status if state else '?'}). "
        "Resume or create a goal before manage done.",
        file=sys.stderr,
    )


def _done_rejected(_state: GoalState | None) -> None:
    print(
        "[goal] REJECTED: No YES-bound evaluator signal for this cycle.",
        file=sys.stderr,
    )
    print(
        "[goal] Run: cursor-goal eval parse-result --stdin "
        '(or parse-result "YES: <reason>") after spawning an evaluator.',
        file=sys.stderr,
    )
    print("[goal] Then retry: cursor-goal manage done", file=sys.stderr)


def _done_rejected_validation(state: GoalState | None) -> None:
    if state is None or state.last_validation_exit_code is None:
        detail = "validation command has not been run"
    else:
        detail = f"validation command exit is {state.last_validation_exit_code}"
    print(f"[goal] REJECTED: {detail}.", file=sys.stderr)
    print("[goal] Run: cursor-goal eval validate", file=sys.stderr)
    print("[goal] Then retry: cursor-goal manage done", file=sys.stderr)


def _done_rejected_audit(_state: GoalState | None) -> None:
    print(
        "[goal] REJECTED: No CLEAR remaining-work audit signal for this cycle.",
        file=sys.stderr,
    )
    print(
        "[goal] Run: cursor-goal eval parse-audit --stdin "
        "after spawning goal-auditor.",
        file=sys.stderr,
    )
    print("[goal] Then retry: cursor-goal manage done", file=sys.stderr)


def _done_rejected_audit_stale(_state: GoalState | None) -> None:
    print(
        "[goal] REJECTED: Working tree changed since CLEAR remaining-work "
        "audit. Spawn goal-auditor again.",
        file=sys.stderr,
    )
    print(
        "[goal] Run: cursor-goal eval parse-audit --stdin "
        "after spawning a new goal-auditor on the current tree.",
        file=sys.stderr,
    )
    print("[goal] Then retry: cursor-goal manage done", file=sys.stderr)


def _done_rejected_audit_confirm(_state: GoalState | None) -> None:
    print(
        "[goal] REJECTED: No confirm-pass CLEAR remaining-work audit "
        "signal for this cycle. Broad goals require "
        "eval audit-prompt --confirm then eval parse-audit --confirm.",
        file=sys.stderr,
    )
    print(
        "[goal] Run: cursor-goal eval parse-audit --confirm --stdin "
        "after spawning a new goal-auditor with eval audit-prompt "
        "--confirm.",
        file=sys.stderr,
    )
    print("[goal] Then retry: cursor-goal manage done", file=sys.stderr)


_DONE_REJECTIONS: dict[str, Callable[[GoalState | None], None]] = {
    "missing": _done_missing,
    "not_pursuing": _done_not_pursuing,
    "rejected": _done_rejected,
    "rejected_validation": _done_rejected_validation,
    "rejected_audit": _done_rejected_audit,
    "rejected_audit_stale": _done_rejected_audit_stale,
    "rejected_audit_confirm": _done_rejected_audit_confirm,
}


def done_rejection_exit(status: str, state: GoalState | None) -> int | None:
    """Print a done rejection and return 1, or None when *status* can proceed."""
    printer = _DONE_REJECTIONS.get(status)
    if printer is None:
        return None
    printer(state)
    return 1
