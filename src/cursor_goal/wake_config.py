"""Leaf wake helpers that must not import :mod:`cursor_goal.wake`.

``wake`` re-exports these names. Keeping them here lets
``import cursor_goal.wake_readiness`` succeed and keeps ``wake.py``
under the module line cap.
"""

from __future__ import annotations

import signal
import sys
from datetime import UTC, datetime

from cursor_goal.logging_config import get_logger
from cursor_goal.state import data_dir
from cursor_goal.win_acl import harden_windows_acl

logger = get_logger("cursor_goal.wake_config")


def _aware_utc(raw: str) -> datetime | None:
    """Parse an ISO timestamp that carries a timezone. Naive stamps are rejected."""
    try:
        stamped = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamped.tzinfo is None:
        logger.info("Wake timestamp rejected (naive): %s", raw)
        return None
    return stamped.astimezone(UTC)


def _loop_acl_ok() -> bool:
    """Return False when Windows ACL re-harden reports failure.

    ``OSError`` stays best-effort so a missing ``icacls`` does not kill the
    loop. A ``False`` return means harden ran and failed; continuing would
    leave goal state in a directory the doctor already treats as unsafe.
    """
    try:
        hardened = harden_windows_acl(data_dir(check_writable=False), force=True)
    except OSError as exc:
        logger.warning("Wake loop ACL re-harden failed: %s", exc)
        return True
    if hardened is False:
        logger.error("Wake loop refused: Windows ACL harden returned False")
        print("[goal] Wake loop: Windows ACL harden failed.", file=sys.stderr)
        return False
    return True


def _request_loop_stop(_signum: int, _frame: object) -> None:
    """Turn SIGTERM into the KeyboardInterrupt path that clears wake.pid."""
    raise KeyboardInterrupt


def _install_loop_stop_signals() -> None:
    """Install the loop's SIGTERM handler. Failure is logged, not fatal."""
    try:
        signal.signal(signal.SIGTERM, _request_loop_stop)
    except (OSError, ValueError, AttributeError) as exc:
        logger.debug("Wake loop signal handler not installed: %s", exc)
