"""CLI dispatch for ``cursor-goal wake``.

Imported from :func:`cursor_goal.wake.cmd_wake` after that module has finished
loading, so lookups go through the live :mod:`cursor_goal.wake` module.
"""

# pylint: disable=protected-access

from __future__ import annotations

import json
import sys

import cursor_goal.wake as wake_mod


def _wake_reject_leftover(leftover: list[str]) -> bool:
    """Print an unexpected-argument error and return True when *leftover* is set."""
    if not leftover:
        return False
    print(
        f"[goal] Error: unexpected arguments: {' '.join(leftover)}",
        file=sys.stderr,
    )
    return True


def _cmd_wake_arm(rest: list[str]) -> int:
    """Handle ``wake arm``."""
    interval, leftover = wake_mod._parse_interval_flag(rest)
    if _wake_reject_leftover(leftover):
        return 1
    if not wake_mod.wake_enabled():
        print("[goal] Wake disabled (CURSOR_GOAL_WAKE=0).")
        return 0
    config = wake_mod.arm(interval=interval)
    print("[goal] Wake armed:")
    print(f"  Interval: {config['interval_s']}s")
    print(f"  Sentinel: {config['sentinel']}")
    print(f"  Notify pattern: {config['notify_pattern']}")
    print("  Start loop in background with notify_on_output, then continue work.")
    try:
        # Looked up on wake so tests can monkeypatch wake.wake_loop_invocation.
        # The name is imported, not re-exported, so the type checker needs the ignore.
        print(f"  {wake_mod.wake_loop_invocation()}")  # type: ignore[attr-defined]
    except ValueError as exc:
        wake_mod.logger.warning("Could not resolve wake loop path: %s", exc)
        print("  (resolve with: manage harness-cmd)")
    return 0


def _cmd_wake_disarm() -> int:
    """Handle ``wake disarm``."""
    existed = wake_mod.disarm(kill_loop=True)
    if existed:
        print("[goal] Wake disarmed.")
    else:
        print("[goal] Wake was not armed.")
    return 0


def _cmd_wake_status() -> int:
    """Handle ``wake status``."""
    report = wake_mod.status_report()
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


def _cmd_wake_loop(rest: list[str]) -> int:
    """Handle ``wake loop``."""
    interval, leftover = wake_mod._parse_interval_flag(rest)
    if _wake_reject_leftover(leftover):
        return 1
    return int(wake_mod.run_loop(interval=interval))


def _refuse_wake_data_dir() -> int | None:
    """Return 1 after printing an insecure-data-dir error, else None."""
    unsafe = wake_mod._refuse_if_data_dir_unsafe()
    if unsafe is None:
        return None
    print(unsafe, file=sys.stderr)
    return 1


def _cmd_wake_dispatch(command: str, rest: list[str]) -> int | None:
    """Run a known wake subcommand, or return None when *command* is unknown."""
    if command == "arm":
        return _cmd_wake_arm(rest)
    if command == "tick":
        return int(wake_mod.tick())
    if command in {"status", "disarm"}:
        refused = _refuse_wake_data_dir()
        if refused is not None:
            return refused
    if command == "disarm":
        return _cmd_wake_disarm()
    if command == "status":
        return _cmd_wake_status()
    if command == "loop":
        return _cmd_wake_loop(rest)
    return None


def _wake_help_exit(argv: list[str]) -> int | None:
    """Print help for an empty or help argv. Return None when argv is a command."""
    if argv and argv[0] not in {"-h", "--help", "help"}:
        return None
    wake_mod._print_help()
    if argv and argv[0] in {"-h", "--help", "help"}:
        return 0
    return 1


def cmd_wake(argv: list[str]) -> int:
    """CLI: wake arm|tick|disarm|status|loop."""
    helped = _wake_help_exit(argv)
    if helped is not None:
        return helped
    command = argv[0]
    rest = argv[1:]
    try:
        handled = _cmd_wake_dispatch(command, rest)
    except ValueError as exc:
        print(f"[goal] Error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"[goal] Error: {exc}", file=sys.stderr)
        return 1
    if handled is not None:
        return handled
    print(f"[goal] Error: unknown wake command: {command}", file=sys.stderr)
    wake_mod._print_help()
    return 1
