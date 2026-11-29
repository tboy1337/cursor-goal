"""Create-command parsing helpers for the manage CLI."""

# pylint: disable=import-outside-toplevel

from __future__ import annotations

import sys
from dataclasses import dataclass

from cursor_goal.doctor import _validation_mode
from cursor_goal.logging_config import get_logger
from cursor_goal.state import (
    MAX_FIELD_CHARS,
    MAX_TURN_BUDGET,
    CorruptGoalError,
    GoalLockTimeoutError,
    GoalState,
    normalize_workdir,
)
from cursor_goal.validation import (
    deny_shell_enabled,
    redact_command,
    redact_secrets,
    try_split_argv,
)

logger = get_logger("cursor_goal.manage")


@dataclass(frozen=True)
class _CreateArgs:
    condition: str
    test_cmd: str
    budget: int
    wake_budget: int | None
    shell_ok: bool
    workdir: str
    force: bool
    native: bool


def _parse_budget(raw: str, *, label: str = "Budget") -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{label} must be a positive integer, got {raw!r}") from exc
    if value < 1:
        raise ValueError(f"{label} must be a positive integer, got {value}")
    if value > MAX_TURN_BUDGET:
        raise ValueError(f"{label} must be <= {MAX_TURN_BUDGET}, got {value}")
    return value


def _normalize_workdir(raw: str) -> str:
    """Expand and validate workdir; return absolute path string or raise ValueError."""
    return normalize_workdir(raw)


class _CreateBuild:
    """Mutable create-flag accumulator. Frozen into :class:`_CreateArgs`."""

    __slots__ = (
        "condition",
        "test_cmd",
        "budget",
        "wake_budget",
        "shell_ok",
        "workdir",
        "force",
        "native",
    )

    def __init__(self) -> None:
        self.condition = ""
        self.test_cmd = ""
        self.budget = 20
        self.wake_budget: int | None = None
        self.shell_ok = False
        self.workdir = ""
        self.force = False
        self.native = False

    def freeze(self) -> _CreateArgs:
        """Return the immutable create arguments."""
        return _CreateArgs(
            condition=self.condition,
            test_cmd=self.test_cmd,
            budget=self.budget,
            wake_budget=self.wake_budget,
            shell_ok=self.shell_ok,
            workdir=self.workdir,
            force=self.force,
            native=self.native,
        )


def _require_flag_value(args: list[str], index: int, flag: str) -> str:
    """Return the value following *flag*, or raise ValueError when it is absent."""
    if index + 1 >= len(args):
        raise ValueError(f"{flag} requires a value")
    return args[index + 1]


def _apply_valued_create_flag(
    parsed: _CreateBuild, args: list[str], index: int
) -> int | None:
    """Apply a value-taking flag. Return the next index, or None if not one."""
    arg = args[index]
    if arg == "--test":
        parsed.test_cmd = _require_flag_value(args, index, arg)
        return index + 2
    if arg == "--budget":
        parsed.budget = _parse_budget(_require_flag_value(args, index, arg))
        return index + 2
    if arg == "--wake-budget":
        parsed.wake_budget = _parse_budget(
            _require_flag_value(args, index, arg), label="Wake budget"
        )
        return index + 2
    if arg == "--workdir":
        parsed.workdir = _require_flag_value(args, index, arg)
        return index + 2
    return None


def _apply_bool_create_flag(parsed: _CreateBuild, arg: str) -> bool:
    """Apply a boolean flag. Return False when *arg* is not one of them."""
    if arg == "--deny-shell":
        parsed.shell_ok = False
        return True
    if arg == "--allow-shell":
        parsed.shell_ok = True
        return True
    if arg == "--force":
        parsed.force = True
        return True
    if arg == "--native":
        parsed.native = True
        return True
    if arg == "--no-native":
        parsed.native = False
        return True
    return False


def _parse_create_argv(argv: list[str]) -> _CreateArgs:
    """Parse create CLI flags into a typed args object."""
    parsed = _CreateBuild()
    args = list(argv)
    if args and not args[0].startswith("--"):
        parsed.condition = args.pop(0)

    index = 0
    while index < len(args):
        valued = _apply_valued_create_flag(parsed, args, index)
        if valued is not None:
            index = valued
            continue
        if _apply_bool_create_flag(parsed, args[index]):
            index += 1
            continue
        raise ValueError(f"Unknown argument: {args[index]}")
    return parsed.freeze()


def _validate_create(args: _CreateArgs) -> str | None:
    """Return an error message if create args are invalid, else None."""
    if not args.condition:
        return (
            "[goal] Error: condition is required. "
            'Usage: cursor-goal manage create "<condition>"'
        )
    if len(args.condition) > MAX_FIELD_CHARS:
        return (
            f"[goal] Error: condition exceeds {MAX_FIELD_CHARS} character limit "
            f"({len(args.condition)} chars)"
        )
    if len(args.test_cmd) > MAX_FIELD_CHARS:
        return (
            f"[goal] Error: validation command exceeds {MAX_FIELD_CHARS} "
            f"character limit ({len(args.test_cmd)} chars)"
        )
    if args.workdir:
        try:
            _normalize_workdir(args.workdir)
        except ValueError as exc:
            return f"[goal] Error: {exc}"
    from cursor_goal.manage import (  # isort: skip
        _refuse_if_data_dir_unsafe,
    )

    return _refuse_if_data_dir_unsafe()


def _refuse_shell_metachar_validation(args: _CreateArgs) -> str | None:
    """Refuse a shell-metachar --test command when shell_ok is false (fail closed)."""
    if not args.test_cmd or args.shell_ok or try_split_argv(args.test_cmd) is not None:
        return None
    if deny_shell_enabled():
        return (
            "[goal] Error: validation requires shell metacharacters but "
            "CURSOR_GOAL_DENY_SHELL is set. Use an argv-safe --test."
        )
    return (
        "[goal] Error: validation requires shell metacharacters but "
        "shell_ok=false. Pass --allow-shell or use an argv-safe --test."
    )


def _create_goal_or_error(
    state: GoalState, *, force: bool
) -> tuple[GoalState | None, int | None]:
    """Create *state* atomically, surfacing corrupt/existing-goal/lock errors.

    Returns ``(created, exit_code)``; when ``exit_code`` is not ``None`` the
    caller should return it immediately (the error has already been printed).
    """
    try:
        from cursor_goal import manage as manage_mod  # isort: skip

        # Surface quarantine before overwrite/create.
        try:
            manage_mod.snapshot_goal(raise_corrupt=True)
        except CorruptGoalError as exc:
            print(f"[goal] Error: {exc}", file=sys.stderr)
            print(
                "[goal] Fix or remove the quarantined goal.json, then retry "
                "(use --force only after clearing corrupt state).",
                file=sys.stderr,
            )
            return None, 1
        created, status = manage_mod.create_goal_atomic(state, force=force)
    except GoalLockTimeoutError as exc:
        print(f"[goal] Error: {exc}", file=sys.stderr)
        return None, 1
    if status == "exists" and created is not None:
        print(
            "[goal] Error: a goal already exists. "
            "Use --force to overwrite, or clear first.",
            file=sys.stderr,
        )
        safe_existing = redact_secrets(created.condition, max_chars=None)
        print(f"[goal] Existing condition: {safe_existing}", file=sys.stderr)
        print(f"[goal] Existing status: {created.status}", file=sys.stderr)
        return None, 1
    return created, None


def _print_created_goal_summary(
    args: _CreateArgs, state: GoalState, *, turn_budget: int, wake_budget: int
) -> None:
    """Print the ``[goal] Goal created:`` summary block for ``cmd_create``."""
    safe_condition = redact_secrets(args.condition, max_chars=None)
    print("[goal] Goal created:")
    print(f"  Condition: {safe_condition}")
    if args.test_cmd:
        print(f"  Validation: {redact_command(args.test_cmd)}")
        mode = _validation_mode(state)
        print(f"  Validation mode: {mode}")
        if mode == "shell":
            print(
                "  Warning: shell-mode validation (trusted-user goal.json). "
                "Prefer argv-safe commands; shell was explicitly enabled "
                "with --allow-shell."
            )
    if state.workdir:
        print(f"  Workdir: {state.workdir}")
    print(f"  Budget: {turn_budget} turns")
    print(f"  Wake budget: {wake_budget} ticks")
    print(f"  Shell ok: {str(args.shell_ok).lower()}")
    if state.native_continuation:
        print("  Native continuation: true")
