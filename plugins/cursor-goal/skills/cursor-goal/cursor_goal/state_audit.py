"""Audit CLEAR signal files.

``cursor_goal.state`` re-exports these helpers. This module imports the lock
and fingerprint primitives from ``state``; ``state`` imports this module at
the bottom of its file so the cycle resolves after those primitives exist.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cursor_goal.bounded_io import read_text_capped
from cursor_goal.goal_schema import GoalState, now_iso
from cursor_goal.logging_config import get_logger

# Circular: state imports this module after defining the names below.
from cursor_goal.state import (  # isort: skip  # pylint: disable=cyclic-import,protected-access
    _audit_response_hash,
    _fingerprint_cwd_for_state,
    atomic_write_text,
    audit_confirm_flag_path,
    audit_flag_path,
    INCOMPLETE_TREE_FINGERPRINT,
    compute_tree_fingerprint,
    data_dir,
    goal_lock,
    load_goal,
)

logger = get_logger("cursor_goal.state_audit")


def _clear_audit_signal_unlocked() -> None:
    flag = audit_flag_path()
    if flag.exists():
        flag.unlink()
        logger.info("Cleared remaining-work audit signal")
    _clear_audit_confirm_signal_unlocked()


def _clear_audit_confirm_signal_unlocked() -> None:
    flag = audit_confirm_flag_path()
    if flag.exists():
        flag.unlink()
        logger.info("Cleared remaining-work confirm audit signal")


def _write_audit_signal_unlocked(
    state: GoalState, *, reason: str, response_text: str = ""
) -> None:
    """Atomically write CLEAR-bound audit signal for *state* (caller holds lock)."""
    data_dir()
    flag = audit_flag_path()
    fingerprint = compute_tree_fingerprint(cwd=_fingerprint_cwd_for_state(state))
    payload = {
        "condition_hash": state.content_hash(),
        "created_at": now_iso(),
        "verdict": "CLEAR",
        "reason": reason,
        "tree_fingerprint": fingerprint,
        "response_hash": _audit_response_hash(response_text),
        "kind": "primary",
    }
    atomic_write_text(
        flag,
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
    )
    logger.info(
        "Recorded remaining-work audit signal hash=%s fingerprint=%s",
        payload["condition_hash"],
        fingerprint[:16],
    )


def _write_audit_confirm_signal_unlocked(
    state: GoalState, *, reason: str, response_text: str
) -> None:
    """Write confirm-pass CLEAR; require a distinct primary CLEAR on this tree."""
    if not _has_audit_signal_unlocked(state):
        raise ValueError(
            "Cannot record confirm CLEAR without a primary CLEAR remaining-work "
            "audit signal"
        )
    if not _audit_fingerprint_matches_unlocked(state):
        raise ValueError(
            "Cannot record confirm CLEAR: primary remaining-work audit is stale "
            "(working tree changed)"
        )
    digest = _audit_response_hash(response_text)
    primary = _read_audit_flag_unlocked() or {}
    prior = str(primary.get("response_hash") or "")
    if prior and prior == digest:
        raise ValueError(
            "Confirm CLEAR response matches the primary CLEAR (copy-paste). "
            "Spawn a new goal-auditor with eval audit-prompt --confirm."
        )
    data_dir()
    flag = audit_confirm_flag_path()
    fingerprint = compute_tree_fingerprint(cwd=_fingerprint_cwd_for_state(state))
    payload = {
        "condition_hash": state.content_hash(),
        "created_at": now_iso(),
        "verdict": "CLEAR",
        "reason": reason,
        "tree_fingerprint": fingerprint,
        "response_hash": digest,
        "kind": "confirm",
    }
    atomic_write_text(
        flag,
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
    )
    logger.info(
        "Recorded remaining-work confirm audit signal hash=%s fingerprint=%s",
        payload["condition_hash"],
        fingerprint[:16],
    )


def has_audit_signal() -> bool:
    """Return True when a CLEAR-bound audit signal matches the current tree."""
    with goal_lock():
        state = load_goal()
        if state is None:
            return False
        return _has_audit_signal_unlocked(
            state
        ) and _audit_fingerprint_matches_unlocked(state)


def has_audit_confirm_signal() -> bool:
    """Return True when a confirm-pass CLEAR matches the current tree."""
    with goal_lock():
        state = load_goal()
        if state is None:
            return False
        return _has_audit_confirm_signal_unlocked(
            state
        ) and _audit_confirm_fingerprint_matches_unlocked(state)


def audit_signal_tree_stale() -> bool:
    """Return True when CLEAR is bound but the working tree changed after it."""
    with goal_lock():
        state = load_goal()
        if state is None:
            return False
        if not _has_audit_signal_unlocked(state):
            return False
        return not _audit_fingerprint_matches_unlocked(state)


def audit_confirm_signal_tree_stale() -> bool:
    """Return True when confirm CLEAR is bound but the tree changed after it."""
    with goal_lock():
        state = load_goal()
        if state is None:
            return False
        if not _has_audit_confirm_signal_unlocked(state):
            return False
        return not _audit_confirm_fingerprint_matches_unlocked(state)


def _has_audit_signal_unlocked(state: GoalState) -> bool:
    return _has_bound_signal_unlocked(
        audit_flag_path(),
        state,
        expected_verdict="CLEAR",
        label="Audit",
    )


def _has_audit_confirm_signal_unlocked(state: GoalState) -> bool:
    return _has_bound_signal_unlocked(
        audit_confirm_flag_path(),
        state,
        expected_verdict="CLEAR",
        label="Audit-confirm",
    )


def _read_audit_flag_unlocked() -> dict[str, Any] | None:
    flag = audit_flag_path()
    if not flag.is_file():
        return None
    try:
        raw = json.loads(read_text_capped(flag))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    return raw


def _stored_tree_fingerprint_matches(stored: str, current: str, *, label: str) -> bool:
    """True when two fingerprints name the same complete tree."""
    if INCOMPLETE_TREE_FINGERPRINT in (stored, current):
        logger.info(
            "%s tree fingerprint incomplete stored=%s current=%s",
            label,
            stored[:16],
            current[:16],
        )
        return False
    if stored != current:
        logger.info(
            "%s tree fingerprint mismatch stored=%s current=%s",
            label,
            stored[:16],
            current[:16],
        )
        return False
    return True


def _audit_fingerprint_matches_unlocked(state: GoalState) -> bool:
    """True when the CLEAR flag's tree fingerprint still matches *state*'s tree.

    Missing ``tree_fingerprint`` (pre-4.3.0 flags) is fail-closed (stale).
    The ``incomplete`` sentinel never matches, including against itself.
    """
    raw = _read_audit_flag_unlocked()
    if raw is None:
        return False
    stored = str(raw.get("tree_fingerprint") or "")
    if not stored:
        logger.warning("Audit CLEAR missing tree_fingerprint; treating as stale")
        return False
    current = compute_tree_fingerprint(cwd=_fingerprint_cwd_for_state(state))
    return _stored_tree_fingerprint_matches(stored, current, label="Audit")


def _read_audit_confirm_flag_unlocked() -> dict[str, Any] | None:
    flag = audit_confirm_flag_path()
    if not flag.is_file():
        return None
    try:
        raw = json.loads(read_text_capped(flag))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    return raw


def _audit_confirm_fingerprint_matches_unlocked(state: GoalState) -> bool:
    """True when the confirm CLEAR flag's tree fingerprint matches *state*."""
    raw = _read_audit_confirm_flag_unlocked()
    if raw is None:
        return False
    stored = str(raw.get("tree_fingerprint") or "")
    if not stored:
        logger.warning(
            "Audit confirm CLEAR missing tree_fingerprint; treating as stale"
        )
        return False
    current = compute_tree_fingerprint(cwd=_fingerprint_cwd_for_state(state))
    return _stored_tree_fingerprint_matches(stored, current, label="Audit confirm")


def _has_bound_signal_unlocked(
    flag: Path,
    state: GoalState,
    *,
    expected_verdict: str,
    label: str,
) -> bool:
    """True when *flag* is a hash-bound signal with *expected_verdict*."""
    if not flag.is_file():
        return False
    try:
        raw = json.loads(read_text_capped(flag))
    except (OSError, json.JSONDecodeError):
        try:
            if flag.stat().st_size == 0:
                logger.warning(
                    "Legacy empty %s signal ignored; re-run parse", label.lower()
                )
        except OSError:
            pass
        return False
    if not isinstance(raw, dict):
        return False
    expected = state.content_hash()
    actual = str(raw.get("condition_hash", ""))
    if actual != expected:
        logger.warning(
            "%s signal hash mismatch (stale/cross-goal); expected=%s got=%s",
            label,
            expected,
            actual,
        )
        return False
    verdict = str(raw.get("verdict", "")).upper()
    if verdict != expected_verdict:
        logger.warning(
            "%s signal missing %s verdict (got %r)",
            label,
            expected_verdict,
            verdict,
        )
        return False
    return True
