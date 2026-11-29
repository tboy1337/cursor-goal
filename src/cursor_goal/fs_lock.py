"""Cross-process exclusive lock helpers for goal.json mutations."""

from __future__ import annotations

import logging
import os
import sys
import time
from typing import IO, Any, cast

logger = logging.getLogger("cursor_goal.fs_lock")
_LOCK_CONTENTION_ERRNOS = {13, 36}
_LOCK_CONTENTION_WINERRORS = {32, 33}


class GoalLockTimeoutError(OSError):
    """Raised when the exclusive goal.lock cannot be acquired in time."""


def _lock_contention(exc: OSError) -> bool:
    """True for lock-busy errors; other OSError values must surface immediately."""
    if isinstance(exc, PermissionError):
        return True
    errno = exc.errno
    winerror = getattr(exc, "winerror", None)
    return errno in _LOCK_CONTENTION_ERRNOS or winerror in _LOCK_CONTENTION_WINERRORS


def lock_timeout_message(timeout_sec: float) -> str:
    approx = int(timeout_sec) if timeout_sec == int(timeout_sec) else timeout_sec
    return (
        f"Could not acquire goal.lock within ~{approx}s; another process may "
        "be holding it. Retry, or check for a stuck cursor-goal process."
    )


def _ensure_windows_lock_byte(handle: IO[bytes]) -> None:
    """Make sure byte 0 exists so msvcrt can lock it."""
    # A concurrent creator can lock byte 0 between a pre-loop tell()==0 and write().
    handle.seek(0, os.SEEK_END)
    if handle.tell() == 0:
        handle.write(b"\0")
        handle.flush()
    handle.seek(0)


def _lock_acquire_windows(handle: IO[bytes], timeout_sec: float) -> None:
    """Exclusive byte-range lock via msvcrt (Windows only)."""
    # Platform-gated import: msvcrt must not be imported on other platforms.
    # Documented exception to the no-inline-imports workspace rule.
    import msvcrt  # isort: skip  # pylint: disable=import-outside-toplevel

    deadline = time.monotonic() + timeout_sec
    while True:
        try:
            _ensure_windows_lock_byte(handle)
            # POSIX stubs omit msvcrt.locking / LK_NBLCK.
            win_crt = cast(Any, msvcrt)
            win_crt.locking(handle.fileno(), win_crt.LK_NBLCK, 1)
            return
        except OSError as exc:
            if not _lock_contention(exc):
                raise
            if time.monotonic() >= deadline:
                raise GoalLockTimeoutError(lock_timeout_message(timeout_sec)) from exc
            time.sleep(0.05)


def _lock_acquire_posix(handle: IO[bytes], timeout_sec: float) -> None:
    """Exclusive flock via fcntl (POSIX only)."""
    # Body stays under a platform check so Windows type-checking skips fcntl.
    if sys.platform != "win32":
        # Platform-gated import: fcntl is unavailable on Windows.
        # Documented exception to the no-inline-imports workspace rule.
        import fcntl  # isort: skip  # pylint: disable=import-outside-toplevel

        deadline = time.monotonic() + timeout_sec
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError as exc:
                if time.monotonic() >= deadline:
                    raise GoalLockTimeoutError(
                        lock_timeout_message(timeout_sec)
                    ) from exc
                time.sleep(0.05)


def lock_acquire(handle: IO[bytes], timeout_sec: float) -> None:
    """Acquire an exclusive lock on *handle* within *timeout_sec* seconds."""
    if sys.platform == "win32":
        _lock_acquire_windows(handle, timeout_sec)
    else:
        _lock_acquire_posix(handle, timeout_sec)


def try_lock_acquire(handle: IO[bytes]) -> bool:
    """Non-blocking exclusive lock. False when another holder already has it."""
    try:
        if sys.platform == "win32":
            import msvcrt  # isort: skip  # pylint: disable=import-outside-toplevel

            _ensure_windows_lock_byte(handle)
            win_crt = cast(Any, msvcrt)
            win_crt.locking(handle.fileno(), win_crt.LK_NBLCK, 1)
        else:
            import fcntl  # isort: skip  # pylint: disable=import-outside-toplevel

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def lock_release(handle: IO[bytes]) -> None:
    """Release a lock previously acquired with :func:`lock_acquire`."""
    # See lock_acquire: platform-gated inline import is intentional.
    if sys.platform == "win32":
        import msvcrt  # isort: skip  # pylint: disable=import-outside-toplevel

        try:
            handle.seek(0)
            win_crt = cast(Any, msvcrt)
            win_crt.locking(handle.fileno(), win_crt.LK_UNLCK, 1)
        except OSError as exc:
            logger.debug("Windows unlock failed: %s", exc)
    else:
        import fcntl  # isort: skip  # pylint: disable=import-outside-toplevel

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
