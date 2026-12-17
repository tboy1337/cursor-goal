"""CLI entry point for cursor-goal."""

from __future__ import annotations

import sys
from collections.abc import Callable

from cursor_goal import __version__
from cursor_goal.evaluate import cmd_eval
from cursor_goal.logging_config import get_logger
from cursor_goal.manage import cmd_manage
from cursor_goal.parse import cmd_parse
from cursor_goal.stop import cmd_stop, emit_empty
from cursor_goal.wake import cmd_wake

logger = get_logger("cursor_goal.cli")


def _cli_args(argv: list[str] | None) -> list[str]:
    """Return explicit argv, or the process arguments after the program name."""
    if argv is None:
        return list(sys.argv[1:])
    return list(argv)


def _help_exit(args: list[str]) -> int | None:
    """Print help for an empty or help argv. Return None when *args* is a command."""
    if args and args[0] not in {"-h", "--help", "help"}:
        return None
    _print_help()
    if args and args[0] in {"-h", "--help", "help"}:
        return 0
    return 1


def _fail_open_stop(exc: BaseException) -> int:
    """Last-resort stop-hook response. Never raises."""
    logger.error("Unhandled stop error (fail-open): %s", exc, exc_info=True)
    try:
        return int(emit_empty())
    except Exception as emit_exc:  # noqa: BLE001 — last resort
        logger.error("Stop emit_empty failed: %s", emit_exc)
        try:
            sys.stdout.write("{}\n")
            sys.stdout.flush()
        except OSError:
            pass
        return 0


def _unhandled_cli_error(command: str, exc: BaseException) -> int:
    """Map an unexpected command error to a process exit code."""
    if command == "stop":
        return _fail_open_stop(exc)
    logger.error("Unhandled error in %s: %s", command, exc, exc_info=True)
    print(f"[cursor-goal] Error: {exc}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    args = _cli_args(argv)
    helped = _help_exit(args)
    if helped is not None:
        return helped

    if args[0] in {"-V", "--version", "version"}:
        print(f"cursor-goal {__version__}")
        return 0

    command = args[0]
    rest = args[1:]
    dispatch: dict[str, Callable[[list[str]], int]] = {
        "parse": cmd_parse,
        "manage": cmd_manage,
        "eval": cmd_eval,
        "stop": cmd_stop,
        "wake": cmd_wake,
    }
    handler = dispatch.get(command)
    if handler is None:
        print(f"[cursor-goal] Unknown command: {command}", file=sys.stderr)
        _print_help()
        return 1

    logger.info("Running command=%s argc=%s", command, len(rest))
    try:
        return int(handler(rest))
    except KeyboardInterrupt:
        print("[cursor-goal] Interrupted.", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001 — agent-facing CLI; stop fail-opens
        return _unhandled_cli_error(command, exc)


def _print_help() -> None:
    print("Usage: cursor-goal <command> [args...]")
    print('  parse "<raw /cursor-goal input>"     Parse input to JSON')
    print("  manage <subcommand> [...]     Goal lifecycle")
    print(
        "                                "
        "(create|status|doctor|harness-cmd|native-on|pause|resume|done|clear)"
    )
    print("  eval <subcommand> [...]       Evaluator harness")
    print(
        "                                "
        "(validate|spawn-config|select-model|prompt|parse-result|parse-audit|"
        "audit-prompt|audit-spawn-config|signal|check)"
    )
    print(
        "  stop                          Cursor stop hook (stdin JSON -> stdout JSON)"
    )
    print("  wake <arm|tick|disarm|status|loop>  Goal wake watchdog")
    print("  --version                     Print package version")


if __name__ == "__main__":
    raise SystemExit(main())
