"""Content hashes for directories git cannot describe."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from cursor_goal.logging_config import get_logger

logger = get_logger("cursor_goal.nongit_fingerprint")

INCOMPLETE_TREE_FINGERPRINT = "incomplete"
NONGIT_SKIP_DIR_NAMES = frozenset(
    {".git", "node_modules", "__pycache__", ".venv", "venv", "dist"}
)
NONGIT_MAX_FILES = 5000
NONGIT_MAX_BYTES = 32 * 1024 * 1024


class _TreeWalkIncomplete(Exception):
    """Non-git fingerprint walk cannot be trusted."""


def _prune_nongit_dirs(dirpath: str, dirnames: list[str]) -> None:
    """Drop skipped and symlinked directories in place for ``os.walk``."""
    kept: list[str] = []
    for name in dirnames:
        if name in NONGIT_SKIP_DIR_NAMES:
            continue
        if (Path(dirpath) / name).is_symlink():
            continue
        kept.append(name)
    dirnames[:] = kept


def _raise_walk_error(exc: OSError) -> None:
    raise exc


def _read_nongit_bytes(path: Path) -> bytes:
    return path.read_bytes()


def _nongit_file_chunk(root: Path, path: Path, total: int) -> tuple[bytes, int]:
    """Return the hash chunk for *path* and the new byte total."""
    try:
        size = path.stat().st_size
    except OSError as exc:
        logger.info("nongit fingerprint stat failed path=%s err=%s", path, exc)
        raise _TreeWalkIncomplete from exc
    if size > NONGIT_MAX_BYTES or total + size > NONGIT_MAX_BYTES:
        logger.info("nongit fingerprint byte cap total=%s size=%s", total, size)
        raise _TreeWalkIncomplete
    try:
        payload = _read_nongit_bytes(path)
    except OSError as exc:
        logger.info("nongit fingerprint read failed path=%s err=%s", path, exc)
        raise _TreeWalkIncomplete from exc
    if total + len(payload) > NONGIT_MAX_BYTES:
        logger.info(
            "nongit fingerprint byte cap after read total=%s n=%s",
            total,
            len(payload),
        )
        raise _TreeWalkIncomplete
    rel = path.relative_to(root).as_posix().encode("utf-8", errors="replace")
    return rel + b"\0" + payload + b"\0", total + len(payload)


def _list_nongit_files(root: Path) -> list[Path]:
    """Return regular files under *root*, or raise when the walk is too large."""
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(
        root, followlinks=False, onerror=_raise_walk_error
    ):
        _prune_nongit_dirs(dirpath, dirnames)
        for name in filenames:
            path = Path(dirpath) / name
            if path.is_symlink() or not path.is_file():
                continue
            found.append(path)
            if len(found) > NONGIT_MAX_FILES:
                logger.info("nongit fingerprint file cap count=%s", len(found))
                raise _TreeWalkIncomplete
    found.sort(key=lambda item: item.relative_to(root).as_posix())
    return found


def nongit_tree_fingerprint(root: Path) -> str:
    """Hash file paths and contents, or return the incomplete sentinel."""
    if not root.is_dir():
        logger.info("nongit fingerprint incomplete: not a directory %s", root)
        return INCOMPLETE_TREE_FINGERPRINT
    hasher = hashlib.sha256()
    hasher.update(b"nongit-v1\0")
    total = 0
    files: list[Path] = []
    try:
        files = _list_nongit_files(root)
        for path in files:
            chunk, total = _nongit_file_chunk(root, path, total)
            hasher.update(chunk)
    except (OSError, _TreeWalkIncomplete, ValueError) as exc:
        logger.info("nongit fingerprint incomplete: %s", exc)
        return INCOMPLETE_TREE_FINGERPRINT
    digest = hasher.hexdigest()
    logger.info(
        "nongit fingerprint files=%s bytes=%s digest=%s",
        len(files),
        total,
        digest[:12],
    )
    return digest
