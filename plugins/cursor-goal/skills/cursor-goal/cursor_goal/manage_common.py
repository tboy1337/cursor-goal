"""Shared manage helpers used by create and other lifecycle commands."""

from __future__ import annotations

from cursor_goal.wake import wake_enabled


def wake_wanted(*, native_requested: bool = False) -> bool:
    """Whether create should pause-for-wake (native continuation skips wake)."""
    if native_requested:
        return False
    return wake_enabled()


def print_native_continuation_notes(*, achieved: bool = False) -> None:
    """Remind the agent how native CreateGoal/UpdateGoal layers with this harness."""
    if achieved:
        print(
            "[goal] Native continuation: call UpdateGoal with status "
            '"complete" so usage accounting is preserved.'
        )
        return
    print(
        "[goal] Native continuation: CreateGoal/UpdateGoal owns keep-going. "
        "Worker stop followups and wake are off. subagentStop still parses "
        "auditor/evaluator. After manage done, call UpdateGoal complete. "
        "Budgets are advisory (native runtime has no turn budget). On "
        "blocked/budget-limited, the user must pause the native /goal "
        "(CLI Ctrl+C / UI pause)."
    )
