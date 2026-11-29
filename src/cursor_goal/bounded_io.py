"""Bounded regular-file reads so untrusted paths cannot stream unbounded input."""

from __future__ import annotations

import os
import stat

from cursor_goal.logging_config import get_logger

logger = get_logger("cursor_goal.bounded_io")

DEFAULT_MAX_BYTES = 1_048_576


def read_text_capped(
    path: os.PathLike[str] | str,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    encoding: str = "utf-8-sig",
) -> str:
    """Read a regular file up to *max_bytes*.

    Symlinks are refused. Oversized files raise ``OSError`` instead of being
    silently truncated, so callers cannot treat a partial secret or JSON
    document as complete.
    """
    target = os.fspath(path)
    if os.path.islink(target):
        raise OSError(f"refusing to read symlink {target}")
    try:
        info = os.lstat(target)
    except OSError:
        logger.debug("capped read lstat failed path=%s", target)
        raise
    if not stat.S_ISREG(info.st_mode):
        raise OSError(f"refusing to read non-regular file {target}")
    if info.st_size > max_bytes:
        raise OSError(f"{target} exceeds {max_bytes} bytes ({info.st_size})")
    with open(target, "rb") as handle:
        payload = handle.read(max_bytes + 1)
    if len(payload) > max_bytes:
        raise OSError(f"{target} exceeds {max_bytes} bytes")
    return payload.decode(encoding, errors="replace")
