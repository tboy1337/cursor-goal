"""Windows ACL harden helpers for the goal data directory."""

from __future__ import annotations

import ctypes
import os
import re
import subprocess
import sys
import threading
from ctypes import wintypes
from pathlib import Path
from typing import Any

from cursor_goal.logging_config import get_logger
from cursor_goal.native_path import windows_system_root_file

logger = get_logger("cursor_goal.win_acl")

# Paths successfully hardened this process.
HARDENED_PATHS: set[str] = set()
# Paths where Windows ACL harden failed in a way that should fail doctor.
ACL_HARDEN_FAILURES: dict[str, str] = {}
_ACL_STATE_LOCK = threading.Lock()
# Windows DOMAIN\user or local user for icacls — reject metacharacters.
_WINDOWS_USERNAME_RE = re.compile(r"^[A-Za-z0-9._$\\-]+$")


def _safe_username(value: str | None) -> str | None:
    """Return *value* when it is a safe icacls grant identity, else None."""
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    if _WINDOWS_USERNAME_RE.fullmatch(text):
        return text
    logger.warning(
        "Ignoring unsafe Windows username for ACL harden: %r",
        text[:64],
    )
    return None


def _is_win32() -> bool:
    """True on native Windows.

    A function (not an inline ``sys.platform`` test) so mypy with
    ``warn_unreachable`` does not treat the opposite platform's body as dead.
    """
    return sys.platform == "win32"


def _windows_logon_name() -> str | None:
    """Current Windows logon name via GetUserNameW (not spoofable env)."""
    if not _is_win32():
        return None
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None
    try:
        get_user_name = windll.advapi32.GetUserNameW
    except AttributeError:
        return None
    try:
        get_user_name.argtypes = [
            ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_ulong),
        ]
        get_user_name.restype = ctypes.c_int
    except (AttributeError, TypeError):
        logger.debug("GetUserNameW argtypes not assignable; using defaults")
    size = ctypes.c_ulong(256)
    buf = ctypes.create_unicode_buffer(size.value)
    try:
        if not get_user_name(buf, ctypes.byref(size)):
            if size.value <= 1:
                return None
            buf = ctypes.create_unicode_buffer(size.value)
            if not get_user_name(buf, ctypes.byref(size)):
                return None
    except (OSError, ValueError, TypeError) as exc:
        logger.debug("GetUserNameW failed: %s", exc)
        return None
    return _safe_username(buf.value)


def _env_usernames() -> list[str]:
    found: list[str] = []
    for key in ("USERNAME", "USER"):
        value = os.environ.get(key, "").strip()
        if value:
            found.append(value)
    return found


def _warn_env_username_mismatch(os_name: str) -> None:
    for env_user in _env_usernames():
        if env_user != os_name:
            logger.warning(
                "Ignoring spoofable USERNAME/USER %r; using OS logon %r",
                env_user[:64],
                os_name[:64],
            )


def _windows_os_identity() -> str | None:
    """OS logon name on real Windows, or None when unavailable / not Windows."""
    if not _is_win32():
        return None
    os_name = _windows_logon_name()
    if os_name is not None:
        return os_name
    try:
        return _safe_username(os.getlogin())
    except OSError:
        return None


def load_win_dll(name: str) -> Any:
    """Load *name* with ``ctypes.WinDLL``.

    POSIX CPython and its type stubs omit ``WinDLL``. Callers treat
    ``AttributeError`` as "no Win32 loader".
    """
    loader = getattr(ctypes, "WinDLL", None)
    if not callable(loader):
        raise AttributeError("ctypes.WinDLL is unavailable")
    return loader(name, use_last_error=True)


def _sid_libraries() -> tuple[Any, Any] | None:
    """Bind advapi32/kernel32 SID helpers, or None when they are unavailable."""
    try:
        advapi32 = load_win_dll("advapi32")
        kernel32 = load_win_dll("kernel32")
        advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
        ]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
    except (AttributeError, OSError, TypeError) as exc:
        logger.debug("SID lookup unavailable: %s", exc)
        return None
    return advapi32, kernel32


def _sid_text_from_token(
    advapi32: Any, kernel32: Any, token: wintypes.HANDLE
) -> str | None:
    """Convert a process token to an ``S-`` SID string."""
    needed = wintypes.DWORD(0)
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    advapi32.GetTokenInformation(token, 1, None, 0, ctypes.byref(needed))
    if needed.value <= 0:
        return None
    buf = ctypes.create_string_buffer(needed.value)
    if not advapi32.GetTokenInformation(
        token, 1, buf, needed.value, ctypes.byref(needed)
    ):
        return None
    sid_ptr = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
    advapi32.ConvertSidToStringSidW.argtypes = [
        wintypes.LPVOID,
        ctypes.POINTER(ctypes.c_wchar_p),
    ]
    advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
    rendered = ctypes.c_wchar_p()
    if not advapi32.ConvertSidToStringSidW(sid_ptr, ctypes.byref(rendered)):
        return None
    sid = rendered.value
    kernel32.LocalFree(rendered)
    if isinstance(sid, str) and sid.startswith("S-"):
        return sid
    return None


def _current_user_sid() -> str | None:
    """Return the current process token's SID, or None if it cannot be read."""
    if os.name != "nt":
        return None
    bound = _sid_libraries()
    if bound is None:
        return None
    advapi32, kernel32 = bound
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(
        kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)
    ):
        return None
    try:
        return _sid_text_from_token(advapi32, kernel32, token)
    except (AttributeError, OSError, TypeError, ValueError) as exc:
        logger.debug("SID lookup failed: %s", exc)
        return None
    finally:
        kernel32.CloseHandle(token)


def windows_username() -> str | None:
    """Best-effort current Windows username for icacls grants.

    On real Windows, prefers ``GetUserNameW`` then ``os.getlogin()`` over
    spoofable ``USERNAME`` / ``USER`` environment variables. Env is a
    last-resort fallback (and the path Linux tests use when ``os.name`` is
    patched to ``nt``). Rejects values with characters that could alter
    icacls grant syntax.
    """
    os_name = _windows_os_identity()
    if os_name is not None:
        _warn_env_username_mismatch(os_name)
        return os_name

    for user in _env_usernames():
        safe = _safe_username(user)
        if safe is not None:
            return safe
    try:
        return _safe_username(os.getlogin())
    except OSError:
        return None


def _pinned_icacls() -> str | None:
    """Absolute System32 icacls.exe, or None (never PATH)."""
    pinned = windows_system_root_file("System32", "icacls.exe")
    return str(pinned) if pinned is not None else None


def acl_harden_disabled() -> bool:
    """Return True when ACL harden is skipped (tests / explicit opt-out)."""
    raw = os.environ.get("CURSOR_GOAL_SKIP_ACL", "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def record_acl_failure(path: Path, reason: str) -> None:
    key = str(path)
    with _ACL_STATE_LOCK:
        ACL_HARDEN_FAILURES[key] = reason
    logger.error("Windows ACL harden failure for %s: %s", path, reason)


def restore_windows_acl_inheritance(icacls: str, path: Path) -> None:
    """Best-effort restore of ACL inheritance after a failed grant."""
    try:
        restore = subprocess.run(  # nosec B603
            [icacls, str(path), "/inheritance:e"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.error(
            "Failed to restore ACL inheritance for %s after grant failure: %s",
            path,
            exc,
        )
        return
    if restore.returncode != 0:
        err = (restore.stderr or restore.stdout or "").strip()
        logger.error(
            "ACL inheritance restore failed for %s: %s",
            path,
            err[:200] or f"exit={restore.returncode}",
        )
        return
    logger.warning(
        "Restored ACL inheritance for %s after failed grant "
        "(directory may still need manual lockdown)",
        path,
    )


def _discard_cached_acl(path: Path, *, force: bool) -> bool:
    """Drop a stale cache entry when *force* is set. True if already hardened."""
    key = str(path)
    with _ACL_STATE_LOCK:
        if force:
            HARDENED_PATHS.discard(key)
        return key in HARDENED_PATHS


def _path_safe_for_icacls(path: Path) -> bool:
    """False when *path* is a reparse point or trust cannot be checked."""
    try:
        from cursor_goal.path_trust import (  # isort: skip  # pylint: disable=import-outside-toplevel
            path_has_symlink_or_reparse,
        )

        if path_has_symlink_or_reparse(path):
            record_acl_failure(
                path, "refusing icacls on a symlink/junction/reparse path"
            )
            return False
    except (OSError, ValueError) as exc:
        record_acl_failure(path, f"could not verify path trust before icacls: {exc}")
        return False
    return True


def _icacls_grant_spec(path: Path) -> tuple[str, str, str] | None:
    """Return ``(icacls, grant, user)`` or None after recording why."""
    user = windows_username()
    if not user:
        record_acl_failure(path, "could not determine a safe Windows username")
        return None
    icacls = _pinned_icacls()
    if not icacls:
        record_acl_failure(
            path,
            "icacls.exe not found under %SystemRoot%\\System32 (PATH is not used)",
        )
        return None
    sid = _current_user_sid()
    principal = f"*{sid}" if sid else user
    grant = f"{principal}:(OI)(CI)F" if path.is_dir() else f"{principal}:F"
    return icacls, grant, user


def _apply_icacls_harden(path: Path, icacls: str, grant: str, user: str) -> bool:
    """Run one icacls strip+grant. Restore inheritance and return False on failure."""
    try:
        completed = subprocess.run(  # nosec B603
            [icacls, str(path), "/inheritance:r", "/grant:r", grant],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        restore_windows_acl_inheritance(icacls, path)
        record_acl_failure(path, f"icacls failed: {exc}")
        return False
    if completed.returncode != 0:
        err = (completed.stderr or completed.stdout or "").strip()
        detail = err[:200] or f"exit={completed.returncode}"
        restore_windows_acl_inheritance(icacls, path)
        record_acl_failure(path, f"icacls harden failed ({detail})")
        return False
    key = str(path)
    with _ACL_STATE_LOCK:
        ACL_HARDEN_FAILURES.pop(key, None)
        HARDENED_PATHS.add(key)
    logger.debug(
        "Windows ACL hardened path=%s user=%s inheritance_stripped=%s",
        path,
        user,
        True,
    )
    return True


def harden_windows_acl(path: Path, *, force: bool = False) -> bool:
    """Best-effort private ACL via one icacls call (no hard deps).

    ``/inheritance:r`` and ``/grant:r`` run together. The grant principal is
    the process token SID (``*S-...``) when Windows returns one, otherwise the
    current username. A failed call restores inheritance (``/inheritance:e``),
    records a doctor hard-fail, and returns ``False`` without caching the path.
    ``CURSOR_GOAL_SKIP_ACL=1`` is test/emergency-only.

    Returns ``True`` when harden succeeded, was skipped (non-Windows / SKIP_ACL),
    or was already hardened this process (unless *force*). Returns ``False`` when
    harden was attempted and failed.
    """
    if os.name != "nt" or acl_harden_disabled():
        return True
    if _discard_cached_acl(path, force=force):
        return True
    if not _path_safe_for_icacls(path):
        return False
    spec = _icacls_grant_spec(path)
    if spec is None:
        return False
    return _apply_icacls_harden(path, spec[0], spec[1], spec[2])


def failure_reason(path: Path) -> str | None:
    """Return recorded ACL harden failure reason for *path*, if any."""
    with _ACL_STATE_LOCK:
        return ACL_HARDEN_FAILURES.get(str(path))
