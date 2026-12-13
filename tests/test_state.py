"""Tests for cursor_goal.state and logging_config."""

from __future__ import annotations

import io
import json
import logging
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

import cursor_goal.nongit_fingerprint as nongit_fp
from cursor_goal.fs_lock import GoalLockTimeoutError, lock_acquire
from cursor_goal.logging_config import get_logger
from cursor_goal.state import (
    INCOMPLETE_TREE_FINGERPRINT,
    GoalState,
    audit_confirm_signal_tree_stale,
    audit_signal_tree_stale,
    clear_eval_signal,
    clear_protocol_signals,
    compute_tree_fingerprint,
    data_dir,
    has_audit_confirm_signal,
    has_audit_signal,
    has_eval_signal,
    load_goal,
    native_continuation_env_disabled,
    record_block_attempt,
    record_parse_audit,
    record_parse_result,
    resolve_native_continuation_flag,
    save_goal,
    set_eval_signal,
    take_condition_updated_pending,
    update_goal_condition,
    update_goal_fields,
)


class _ListHandler(logging.Handler):
    """Collect log records emitted while a swallowed error is exercised."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@contextmanager
def _captured_logs(logger_name: str) -> Iterator[list[logging.LogRecord]]:
    """Yield records from *logger_name*, including debug, then restore it."""
    logger = logging.getLogger(logger_name)
    previous = logger.level
    logger.setLevel(logging.DEBUG)
    handler = _ListHandler()
    logger.addHandler(handler)
    try:
        yield handler.records
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous)


def test_data_dir_default_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CURSOR_GOAL_DATA", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    # On Windows Path.home() uses USERPROFILE; set both.
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    path = data_dir()
    assert path.is_dir()
    assert path.name == "data"


def test_load_goal_corrupt_json(goal_home: Path) -> None:
    (goal_home / "goal.json").write_text("{not-json", encoding="utf-8")
    assert load_goal() is None


def test_load_goal_non_object(goal_home: Path) -> None:
    (goal_home / "goal.json").write_text("[1,2]\n", encoding="utf-8")
    assert load_goal() is None


def test_update_goal_fields_no_goal(goal_home: Path) -> None:
    assert update_goal_fields(last_reason="x") is None


def test_update_goal_fields_ignores_unknown(goal_home: Path) -> None:
    state = GoalState(condition="c", created_at="t", status="pursuing")
    save_goal(state)
    updated = update_goal_fields(last_reason="ok", not_a_field="nope")
    assert updated is not None
    assert updated.last_reason == "ok"
    raw = json.loads((goal_home / "goal.json").read_text(encoding="utf-8"))
    assert "not_a_field" not in raw


def test_logging_reset_closes_handlers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from cursor_goal import logging_config as log_mod

    monkeypatch.setenv("CURSOR_GOAL_LOG_FILE", str(tmp_path / "r.log"))
    log_mod._reset_for_tests()
    log_mod.get_logger("cursor_goal.reset_test")
    log_mod._reset_for_tests()
    log_mod._reset_for_tests()  # second reset is a no-op-ish cleanup


def test_logging_reset_handler_close_oserror(monkeypatch: pytest.MonkeyPatch) -> None:
    from cursor_goal import logging_config as log_mod

    class BadHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            del record

        def close(self) -> None:
            raise OSError("close failed")

    log_mod._reset_for_tests()
    root = logging.getLogger("cursor_goal")
    root.addHandler(BadHandler())
    log_mod._CONFIGURED = True
    log_mod._LOG_FILE_HANDLE = None
    log_mod._reset_for_tests()


def test_fs_lock_unix_release(monkeypatch: pytest.MonkeyPatch) -> None:
    from cursor_goal import fs_lock as fs_lock_mod

    class Handle:
        def fileno(self) -> int:
            return 3

        def seek(self, *_a: object, **_k: object) -> None:
            return None

    calls: list[object] = []

    fake_fcntl = type(sys)("fcntl")
    fake_fcntl.flock = lambda *a, **k: calls.append(a)
    fake_fcntl.LOCK_UN = 8
    monkeypatch.setitem(sys.modules, "fcntl", fake_fcntl)
    monkeypatch.setattr(sys, "platform", "linux")
    fs_lock_mod.lock_release(Handle())  # type: ignore[arg-type]
    assert calls


def test_get_logger_reuses_handlers(monkeypatch: pytest.MonkeyPatch) -> None:
    from cursor_goal import logging_config as log_mod

    monkeypatch.setenv("CURSOR_GOAL_LOG", "DEBUG")
    log_mod._reset_for_tests()
    name = "cursor_goal.test_logger_unique"
    existing = logging.getLogger(name)
    existing.handlers.clear()
    first = get_logger(name)
    second = get_logger(name)
    assert first is second
    root = logging.getLogger("cursor_goal")
    assert len(root.handlers) >= 1
    assert len(first.handlers) == 0
    assert first.propagate is True


def test_load_goal_corrupt_numeric_fields(goal_home: Path) -> None:
    (goal_home / "goal.json").write_text(
        json.dumps({"condition": "x", "turn_budget": "nope", "turns_used": 0}),
        encoding="utf-8",
    )
    assert load_goal() is None


def test_save_goal_writes_schema_version(goal_home: Path) -> None:
    save_goal(GoalState(condition="c", created_at="t", status="pursuing"))
    raw = json.loads((goal_home / "goal.json").read_text(encoding="utf-8"))
    assert raw["schema_version"] == 1
    assert raw["wake_budget"] == 200
    assert raw["shell_ok"] is False
    assert raw.get("workdir", "") == ""


def test_from_dict_defaults_and_rejects_unsupported_schema(goal_home: Path) -> None:
    del goal_home  # fixture sets CURSOR_GOAL_DATA
    state = GoalState.from_dict(
        {
            "condition": "current",
            "turn_budget": 20,
            "turns_used": 0,
            "wake_ticks": 5,
            "schema_version": 1,
            "status": "pursuing",
            "active": True,
        }
    )
    assert state.wake_budget == 200
    # Missing shell_ok defaults to False.
    assert state.shell_ok is False
    assert state.wake_ticks == 5
    assert state.status == "pursuing"
    assert state.workdir == ""
    assert state.schema_version == 1
    assert state.block_streak == 0
    assert state.condition_updated_pending is False
    assert state.native_continuation is False
    assert state.last_block_reason == ""

    with pytest.raises(ValueError, match="unsupported schema_version"):
        GoalState.from_dict(
            {
                "condition": "old",
                "turn_budget": 20,
                "turns_used": 0,
                "schema_version": 2,
                "status": "pursuing",
                "active": True,
            }
        )
    with pytest.raises(ValueError, match="unsupported schema_version"):
        GoalState.from_dict(
            {
                "condition": "old",
                "turn_budget": 20,
                "turns_used": 0,
                "schema_version": 4,
                "status": "pursuing",
                "active": True,
            }
        )


def test_from_dict_accepts_schema_version_1(goal_home: Path) -> None:
    del goal_home
    state = GoalState.from_dict(
        {
            "condition": "v1",
            "turn_budget": 10,
            "turns_used": 0,
            "wake_ticks": 0,
            "wake_budget": 100,
            "shell_ok": False,
            "workdir": "/tmp/work",
            "schema_version": 1,
            "status": "pursuing",
            "active": True,
        }
    )
    assert state.schema_version == 1
    assert state.shell_ok is False
    assert state.workdir == "/tmp/work"


def test_load_goal_rejects_unknown_schema(goal_home: Path) -> None:
    (goal_home / "goal.json").write_text(
        json.dumps(
            {
                "condition": "x",
                "turn_budget": 5,
                "turns_used": 0,
                "schema_version": 99,
            }
        ),
        encoding="utf-8",
    )
    assert load_goal() is None


def test_eval_signal_bound_to_goal_hash(goal_home: Path) -> None:
    save_goal(
        GoalState(
            condition="first",
            created_at="t1",
            status="pursuing",
            active=True,
        )
    )
    set_eval_signal()
    assert has_eval_signal() is True
    raw = json.loads((goal_home / "goal-eval-done").read_text(encoding="utf-8"))
    assert raw["verdict"] == "YES"
    # Overwrite goal identity without clearing signal
    save_goal(
        GoalState(
            condition="second",
            created_at="t2",
            status="pursuing",
            active=True,
        )
    )
    assert has_eval_signal() is False
    clear_eval_signal()
    assert has_eval_signal() is False


def test_audit_signal_bound_to_goal_hash(goal_home: Path) -> None:
    save_goal(
        GoalState(
            condition="first",
            created_at="t1",
            status="pursuing",
            active=True,
        )
    )
    updated = record_parse_audit("CLEAR", "nothing remains")
    assert updated is not None
    assert has_audit_signal() is True
    raw = json.loads((goal_home / "goal-audit-clear").read_text(encoding="utf-8"))
    assert raw["verdict"] == "CLEAR"
    save_goal(
        GoalState(
            condition="second",
            created_at="t2",
            status="pursuing",
            active=True,
        )
    )
    assert has_audit_signal() is False


def test_record_parse_audit_remaining_clears_yes(goal_home: Path) -> None:
    save_goal(
        GoalState(
            condition="c",
            created_at="t",
            status="pursuing",
            active=True,
        )
    )
    set_eval_signal()
    record_parse_audit("CLEAR", "first pass")
    assert has_eval_signal() is True
    assert has_audit_signal() is True
    record_parse_audit("REMAINING", "src/foo.py still leaks")
    assert has_audit_signal() is False
    assert has_eval_signal() is False


def test_has_audit_signal_no_goal(goal_home: Path) -> None:
    assert has_audit_signal() is False


def test_record_parse_audit_stores_tree_fingerprint(goal_home: Path) -> None:
    save_goal(
        GoalState(
            condition="c",
            created_at="t",
            status="pursuing",
            active=True,
        )
    )
    record_parse_audit("CLEAR", "nothing remains")
    raw = json.loads((goal_home / "goal-audit-clear").read_text(encoding="utf-8"))
    assert raw["verdict"] == "CLEAR"
    assert isinstance(raw.get("tree_fingerprint"), str)
    assert raw["tree_fingerprint"]
    assert has_audit_signal() is True
    assert audit_signal_tree_stale() is False


def test_has_audit_signal_false_when_fingerprint_missing(goal_home: Path) -> None:
    save_goal(
        GoalState(
            condition="c",
            created_at="t",
            status="pursuing",
            active=True,
        )
    )
    record_parse_audit("CLEAR", "nothing remains")
    flag = goal_home / "goal-audit-clear"
    raw = json.loads(flag.read_text(encoding="utf-8"))
    del raw["tree_fingerprint"]
    flag.write_text(json.dumps(raw), encoding="utf-8")
    assert has_audit_signal() is False
    assert audit_signal_tree_stale() is True


def test_clear_protocol_signals_removes_yes_and_clear(goal_home: Path) -> None:
    save_goal(
        GoalState(
            condition="c",
            created_at="t",
            status="pursuing",
            active=True,
        )
    )
    set_eval_signal()
    record_parse_audit("CLEAR", "nothing remains")
    assert has_eval_signal() is True
    assert has_audit_signal() is True
    record_parse_audit(
        "CLEAR",
        "confirm independent",
        confirm=True,
        response_text="EXPLORED:\nCLEAR: confirm independent\n",
    )
    assert has_audit_confirm_signal() is True
    clear_protocol_signals()
    assert has_eval_signal() is False
    assert has_audit_signal() is False
    assert has_audit_confirm_signal() is False


def test_has_audit_confirm_signal_no_goal(goal_home: Path) -> None:
    assert has_audit_confirm_signal() is False
    assert audit_confirm_signal_tree_stale() is False


def test_compute_tree_fingerprint_nongit_changes_with_bytes(tmp_path: Path) -> None:
    target = tmp_path / "a.txt"
    target.write_text("x\n", encoding="utf-8")
    first = compute_tree_fingerprint(cwd=str(tmp_path))
    assert first != INCOMPLETE_TREE_FINGERPRINT
    target.write_text("y\n", encoding="utf-8")
    second = compute_tree_fingerprint(cwd=str(tmp_path))
    assert second != first
    assert second != INCOMPLETE_TREE_FINGERPRINT


def test_compute_tree_fingerprint_git_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("cursor_goal.state.shutil.which", lambda _name: None)
    first = compute_tree_fingerprint(cwd=str(tmp_path))
    second = compute_tree_fingerprint(cwd=str(tmp_path))
    assert first == second
    assert first != INCOMPLETE_TREE_FINGERPRINT


def test_nongit_fingerprint_incomplete_over_file_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("cursor_goal.nongit_fingerprint.NONGIT_MAX_FILES", 1)
    (tmp_path / "a.txt").write_text("a\n", encoding="utf-8")
    (tmp_path / "b.txt").write_text("b\n", encoding="utf-8")
    assert compute_tree_fingerprint(cwd=str(tmp_path)) == INCOMPLETE_TREE_FINGERPRINT


def test_nongit_fingerprint_incomplete_when_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.txt").write_text("a\n", encoding="utf-8")

    def boom(_path: Path) -> bytes:
        raise OSError("denied")

    monkeypatch.setattr("cursor_goal.nongit_fingerprint._read_nongit_bytes", boom)
    assert compute_tree_fingerprint(cwd=str(tmp_path)) == INCOMPLETE_TREE_FINGERPRINT


def test_nongit_fingerprint_skips_vendor_and_symlink_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    left = tmp_path / "left"
    right = tmp_path / "right"
    left.mkdir()
    right.mkdir()
    (left / "a.txt").write_text("a\n", encoding="utf-8")
    (right / "a.txt").write_text("a\n", encoding="utf-8")
    (left / "sub").mkdir()
    (right / "sub").mkdir()
    (left / "sub" / "b.txt").write_text("b\n", encoding="utf-8")
    (right / "sub" / "b.txt").write_text("b\n", encoding="utf-8")
    vendor = left / "node_modules"
    vendor.mkdir()
    (vendor / "secret.txt").write_text("nope\n", encoding="utf-8")
    linked = left / "linked"
    linked.mkdir()
    (linked / "secret.txt").write_text("nope\n", encoding="utf-8")
    (left / "link.txt").write_text("skip\n", encoding="utf-8")
    real_is_symlink = Path.is_symlink

    def fake_is_symlink(self: Path) -> bool:
        if self.name in {"linked", "link.txt"}:
            return True
        return real_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
    assert nongit_fp.nongit_tree_fingerprint(left) == nongit_fp.nongit_tree_fingerprint(
        right
    )


def test_nongit_fingerprint_incomplete_on_caps_and_stat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "a.txt"
    target.write_bytes(b"ab")
    monkeypatch.setattr(nongit_fp, "NONGIT_MAX_BYTES", 1)
    assert nongit_fp.nongit_tree_fingerprint(tmp_path) == INCOMPLETE_TREE_FINGERPRINT

    monkeypatch.setattr(nongit_fp, "NONGIT_MAX_BYTES", 4)

    def oversized(_path: Path) -> bytes:
        return b"0123456789"

    monkeypatch.setattr(nongit_fp, "_read_nongit_bytes", oversized)
    assert nongit_fp.nongit_tree_fingerprint(tmp_path) == INCOMPLETE_TREE_FINGERPRINT

    real_stat = Path.stat

    def deny_stat(self: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        if self.name == "a.txt":
            raise OSError("stat denied")
        return real_stat(self, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "stat", deny_stat)
    assert nongit_fp.nongit_tree_fingerprint(tmp_path) == INCOMPLETE_TREE_FINGERPRINT


def test_nongit_fingerprint_incomplete_when_root_is_file(tmp_path: Path) -> None:
    target = tmp_path / "a.txt"
    target.write_text("a\n", encoding="utf-8")
    assert nongit_fp.nongit_tree_fingerprint(target) == INCOMPLETE_TREE_FINGERPRINT
    with pytest.raises(OSError, match="walk"):
        nongit_fp._raise_walk_error(OSError("walk"))


def test_incomplete_fingerprint_does_not_match_itself(
    goal_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cursor_goal.state_audit import _audit_fingerprint_matches_unlocked

    del goal_home
    save_goal(GoalState(condition="c", created_at="t", status="pursuing", active=True))
    monkeypatch.setattr(
        "cursor_goal.state_audit.compute_tree_fingerprint",
        lambda **_kwargs: INCOMPLETE_TREE_FINGERPRINT,
    )
    record_parse_audit("CLEAR", "nothing remains")
    state = load_goal()
    assert state is not None
    assert _audit_fingerprint_matches_unlocked(state) is False


def test_compute_tree_fingerprint_git_repo(tmp_path: Path) -> None:
    subprocess.run(
        ["git", "init"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        timeout=30,
    )
    (tmp_path / "a.txt").write_text("x\n", encoding="utf-8")
    first = compute_tree_fingerprint(cwd=str(tmp_path))
    assert first != INCOMPLETE_TREE_FINGERPRINT
    (tmp_path / "b.txt").write_text("y\n", encoding="utf-8")
    second = compute_tree_fingerprint(cwd=str(tmp_path))
    assert second != first


def test_eval_signal_rejects_missing_verdict(goal_home: Path) -> None:
    save_goal(GoalState(condition="c", created_at="t", status="pursuing", active=True))
    state = load_goal()
    assert state is not None
    (goal_home / "goal-eval-done").write_text(
        json.dumps({"condition_hash": state.content_hash(), "created_at": "t"}),
        encoding="utf-8",
    )
    assert has_eval_signal() is False


def test_legacy_empty_eval_signal_rejected(goal_home: Path) -> None:
    save_goal(GoalState(condition="c", created_at="t", status="pursuing", active=True))
    (goal_home / "goal-eval-done").write_text("", encoding="utf-8")
    assert has_eval_signal() is False


def test_set_eval_signal_without_goal(goal_home: Path) -> None:
    set_eval_signal()
    assert not (goal_home / "goal-eval-done").exists()


def test_has_eval_signal_corrupt_json(goal_home: Path) -> None:
    save_goal(GoalState(condition="c", created_at="t", status="pursuing", active=True))
    (goal_home / "goal-eval-done").write_text("{not-json", encoding="utf-8")
    assert has_eval_signal() is False


def test_has_eval_signal_non_object(goal_home: Path) -> None:
    save_goal(GoalState(condition="c", created_at="t", status="pursuing", active=True))
    (goal_home / "goal-eval-done").write_text("[1]\n", encoding="utf-8")
    assert has_eval_signal() is False


def test_chmod_private_best_effort(
    goal_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cursor_goal.state as state_mod

    calls: list[tuple[object, ...]] = []

    def fake_chmod(path: object, mode: int) -> None:
        calls.append((path, mode))
        raise OSError("denied")

    monkeypatch.setattr(state_mod.os, "chmod", fake_chmod)
    monkeypatch.setattr(state_mod.os, "name", "posix")
    state_mod._chmod_private(goal_home / "goal.json")
    assert calls


def test_chmod_private_noop_on_windows(
    goal_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cursor_goal.state as state_mod

    calls: list[object] = []

    def fake_chmod(*_a: object, **_k: object) -> None:
        calls.append(True)

    monkeypatch.setattr(state_mod.os, "name", "nt")
    monkeypatch.setattr(state_mod.os, "chmod", fake_chmod)
    state_mod._chmod_private(goal_home / "goal.json")
    assert not calls


def test_warn_if_world_writable(
    goal_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cursor_goal.path_trust as path_trust_mod

    class FakeStat:
        st_mode = 0o777

    monkeypatch.setattr(path_trust_mod.os, "name", "posix")
    monkeypatch.setattr(Path, "stat", lambda self: FakeStat())
    with _captured_logs("cursor_goal.path_trust") as records:
        path_trust_mod._warn_if_world_writable(goal_home)
    assert any("group/world-writable" in record.getMessage() for record in records)


def test_warn_if_world_writable_noop_on_windows(
    goal_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cursor_goal.path_trust as path_trust_mod

    monkeypatch.setattr(path_trust_mod.os, "name", "nt")
    with _captured_logs("cursor_goal.path_trust") as records:
        path_trust_mod._warn_if_world_writable(goal_home)
    assert records == []


def test_warn_if_world_writable_stat_oserror(
    goal_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cursor_goal.path_trust as path_trust_mod

    def boom_stat(self: Path) -> object:
        raise OSError("stat failed")

    monkeypatch.setattr(path_trust_mod.os, "name", "posix")
    monkeypatch.setattr(Path, "stat", boom_stat)
    with _captured_logs("cursor_goal.path_trust") as records:
        path_trust_mod._warn_if_world_writable(goal_home)
    assert any("Could not stat" in record.getMessage() for record in records)
    assert not any(record.levelno >= logging.WARNING for record in records)


def test_lock_acquire_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    import cursor_goal.state as state_mod

    calls: list[tuple[object, ...]] = []

    class Handle:
        def __init__(self) -> None:
            self._pos = 0
            self._size = 0

        def fileno(self) -> int:
            return 3

        def seek(self, offset: int, whence: int = 0) -> None:
            if whence == os.SEEK_END:
                self._pos = self._size
            else:
                self._pos = offset

        def tell(self) -> int:
            return self._pos

        def write(self, data: bytes) -> int:
            self._size += len(data)
            self._pos += len(data)
            return len(data)

        def flush(self) -> None:
            return None

    def fake_locking(fd: int, mode: int, nbytes: int) -> None:
        calls.append((fd, mode, nbytes))

    fake_msvcrt = type(sys)("msvcrt")
    fake_msvcrt.locking = fake_locking
    fake_msvcrt.LK_LOCK = 1
    fake_msvcrt.LK_NBLCK = 2
    monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)
    monkeypatch.setattr(sys, "platform", "win32")
    state_mod._lock_acquire(Handle())
    assert calls == [(3, 2, 1)]


def test_set_eval_signal_rejects_non_yes(goal_home: Path) -> None:
    save_goal(GoalState(condition="c", created_at="t", status="pursuing", active=True))
    set_eval_signal(verdict="NO", reason="nope")
    assert not (goal_home / "goal-eval-done").exists()


def test_has_eval_signal_no_goal(goal_home: Path) -> None:
    assert has_eval_signal() is False


def test_lock_release_oserror(goal_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import cursor_goal.state as state_mod

    class Boom:
        def fileno(self) -> int:
            return 1

        def seek(self, _n: int) -> None:
            return None

    calls: list[object] = []

    def boom_locking(*_a: object, **_k: object) -> None:
        calls.append(True)
        raise OSError("unlock failed")

    fake_msvcrt = type(sys)("msvcrt")
    fake_msvcrt.locking = boom_locking
    fake_msvcrt.LK_UNLCK = 2
    monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)
    monkeypatch.setattr(sys, "platform", "win32")
    with _captured_logs("cursor_goal.fs_lock") as records:
        state_mod._lock_release(Boom())
    assert calls == [True]
    assert any("Windows unlock failed" in record.getMessage() for record in records)


def _hold_goal_lock_until_release(
    data_env: str, ready_path: str, release_path: str
) -> None:
    """Hold goal.lock until *release_path* appears. Spawn-safe worker."""
    from pathlib import Path

    from cursor_goal.state import goal_lock

    os.environ["CURSOR_GOAL_DATA"] = data_env
    os.environ["CURSOR_GOAL_SKIP_ACL"] = "1"
    os.environ["CURSOR_GOAL_WAKE"] = "0"
    ready = Path(ready_path)
    release = Path(release_path)
    with goal_lock():
        ready.write_text("ready", encoding="utf-8")
        deadline = time.monotonic() + 8.0
        while not release.is_file():
            if time.monotonic() >= deadline:
                return
            time.sleep(0.05)


def _lock_stress_worker(data_env: str, counter_path: str, iterations: int) -> None:
    """Module-level worker so Windows spawn can pickle it."""
    import time
    from pathlib import Path

    from cursor_goal.state import goal_lock

    os.environ["CURSOR_GOAL_DATA"] = data_env
    path = Path(counter_path)
    for _ in range(iterations):
        with goal_lock():
            value = int(path.read_text(encoding="utf-8"))
            time.sleep(0.002)
            path.write_text(str(value + 1), encoding="utf-8")


@pytest.mark.timeout(90)
def test_goal_lock_concurrent_multiprocess(goal_home: Path) -> None:
    """Cross-process exclusive lock: workers serialize writes to a shared counter."""
    import multiprocessing

    counter_path = goal_home / "lock_counter.txt"
    counter_path.write_text("0", encoding="utf-8")
    data_env = str(goal_home)
    workers = 4
    iterations = 5

    ctx = multiprocessing.get_context("spawn")
    procs = [
        ctx.Process(
            target=_lock_stress_worker,
            args=(data_env, str(counter_path), iterations),
        )
        for _ in range(workers)
    ]
    for proc in procs:
        proc.start()
    for proc in procs:
        proc.join(timeout=60)
        assert proc.exitcode == 0
    assert counter_path.read_text(encoding="utf-8") == str(workers * iterations)


@pytest.mark.timeout(9)
def test_cross_process_goal_lock_times_out(goal_home: Path, tmp_path: Path) -> None:
    """A second process must fail fast when goal.lock is already held."""
    import multiprocessing

    ready = tmp_path / "lock-ready"
    release = tmp_path / "lock-release"
    ctx = multiprocessing.get_context("spawn")
    proc = ctx.Process(
        target=_hold_goal_lock_until_release,
        args=(str(goal_home), str(ready), str(release)),
    )
    proc.start()
    handle = None
    try:
        deadline = time.monotonic() + 5
        while not ready.is_file() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert ready.is_file()
        handle = open(goal_home / "goal.lock", "a+b")  # noqa: SIM115 — closed below
        started = time.monotonic()
        with pytest.raises(GoalLockTimeoutError, match="goal.lock"):
            lock_acquire(handle, 0.35)
        assert time.monotonic() - started < 5
    finally:
        if handle is not None:
            handle.close()
        release.write_text("go", encoding="utf-8")
        proc.join(timeout=5)
        if proc.is_alive():
            proc.terminate()
            proc.join(timeout=2)
    assert proc.exitcode == 0


def test_active_string_false_is_corrupt(goal_home: Path) -> None:
    (goal_home / "goal.json").write_text(
        json.dumps(
            {
                "active": "false",
                "condition": "c",
                "turn_budget": 5,
                "turns_used": 0,
                "status": "pursuing",
                "schema_version": 1,
            }
        ),
        encoding="utf-8",
    )
    from cursor_goal.state import CorruptGoalError

    with pytest.raises(CorruptGoalError):
        load_goal(raise_corrupt=True)
    assert load_goal() is None
    assert list(goal_home.glob("goal.json.corrupt.*"))


def test_update_goal_fields_rejects_bad_types(goal_home: Path) -> None:
    save_goal(GoalState(condition="c", created_at="t", status="pursuing"))
    with pytest.raises(ValueError, match="boolean"):
        update_goal_fields(active="false")


def test_record_parse_result_atomic_vs_clear(goal_home: Path) -> None:
    """YES signal must bind to the goal present under the same lock as write."""
    from cursor_goal.state import create_goal_atomic, record_parse_result

    state = GoalState(
        condition="first",
        created_at="t1",
        status="pursuing",
        active=True,
    )
    created, status = create_goal_atomic(state)
    assert status == "ok"
    assert created is not None
    updated = record_parse_result("YES", "ok")
    assert updated is not None
    assert has_eval_signal() is True
    # Clear + create new goal under lock clears prior signal semantics
    second = GoalState(
        condition="second",
        created_at="t2",
        status="pursuing",
        active=True,
    )
    create_goal_atomic(second, force=True)
    assert has_eval_signal() is False


def test_create_goal_atomic_exists(goal_home: Path) -> None:
    from cursor_goal.state import create_goal_atomic

    first = GoalState(condition="a", created_at="t", status="pursuing", active=True)
    assert create_goal_atomic(first)[1] == "ok"
    second = GoalState(condition="b", created_at="t2", status="pursuing", active=True)
    existing, status = create_goal_atomic(second)
    assert status == "exists"
    assert existing is not None
    assert existing.condition == "a"


def test_create_goal_atomic_exists_paused(goal_home: Path) -> None:
    from cursor_goal.state import create_goal_atomic

    first = GoalState(condition="a", created_at="t", status="paused", active=False)
    assert create_goal_atomic(first)[1] == "ok"
    second = GoalState(condition="b", created_at="t2", status="pursuing", active=True)
    existing, status = create_goal_atomic(second)
    assert status == "exists"
    assert existing is not None
    assert existing.condition == "a"


def test_clamp_turn_budget_bounds() -> None:
    from cursor_goal.state import clamp_turn_budget

    assert clamp_turn_budget(20) == 20
    assert clamp_turn_budget(999) == 500
    with pytest.raises(ValueError):
        clamp_turn_budget(0)


def test_refuse_if_data_dir_insecure_message(
    goal_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cursor_goal import path_trust as path_trust_mod
    from cursor_goal import state as state_mod

    monkeypatch.setattr(path_trust_mod, "data_dir_is_insecure", lambda path=None: True)
    monkeypatch.setattr(
        path_trust_mod, "data_dir", lambda check_writable=False: goal_home
    )
    msg = state_mod.refuse_if_data_dir_insecure()
    assert msg is not None
    assert "insecure" in msg

    monkeypatch.setattr(path_trust_mod, "data_dir_is_insecure", lambda path=None: False)
    assert state_mod.refuse_if_data_dir_insecure() is None


def test_data_dir_is_insecure_symlink_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cursor_goal import state as state_mod

    class Fake:
        def expanduser(self) -> Fake:
            return self

        def is_absolute(self) -> bool:
            return True

        @property
        def parent(self) -> Fake:
            return self

        def is_symlink(self) -> bool:
            return True

        def lstat(self) -> object:
            raise AssertionError("lstat should not run for symlink")

    monkeypatch.setattr(state_mod.os, "name", "posix")
    assert state_mod.data_dir_is_insecure(Fake()) is True  # type: ignore[arg-type]


def test_real_symlink_data_dir_is_insecure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CURSOR_GOAL_DATA pointing at a symlink must be treated as insecure."""
    from cursor_goal import state as state_mod

    target = tmp_path / "real-data"
    target.mkdir()
    link = tmp_path / "link-data"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Cannot create symlinks without elevated privileges: {exc}")

    assert state_mod.path_has_symlink_or_reparse(link) is True
    monkeypatch.setenv("CURSOR_GOAL_DATA", str(link))
    assert state_mod.data_dir_is_insecure() is True
    assert (
        state_mod.path_has_symlink_or_reparse(state_mod.configured_data_dir_path())
        is True
    )


def test_path_has_symlink_or_reparse_mocked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from cursor_goal import path_trust as path_trust_mod
    from cursor_goal import state as state_mod

    normal = tmp_path / "normal-data"
    normal.mkdir()
    assert state_mod.path_has_symlink_or_reparse(normal) is False

    monkeypatch.setattr(
        path_trust_mod, "_windows_path_is_reparse_point", lambda _p: True
    )
    monkeypatch.setattr(path_trust_mod.os, "name", "nt")
    assert state_mod.path_has_symlink_or_reparse(normal) is True


def test_data_dir_refuses_mkdir_through_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cursor_goal import path_trust as path_trust_mod
    from cursor_goal import state as state_mod

    linkish = tmp_path / "linkish"
    monkeypatch.setenv("CURSOR_GOAL_DATA", str(linkish))
    monkeypatch.setattr(path_trust_mod, "path_has_symlink_or_reparse", lambda _p: True)
    result = state_mod.data_dir(check_writable=False)
    assert not linkish.exists()
    assert "linkish" in str(result)


def test_from_dict_clamps_oversized_condition() -> None:
    from cursor_goal.state import MAX_FIELD_CHARS, GoalState

    state = GoalState.from_dict(
        {
            "active": True,
            "condition": "c" * (MAX_FIELD_CHARS + 50),
            "validation_command": "v" * (MAX_FIELD_CHARS + 10),
            "turn_budget": 5,
            "turns_used": 0,
            "status": "pursuing",
            "schema_version": 1,
            "workdir": "w" * (MAX_FIELD_CHARS + 5),
        }
    )
    assert len(state.condition) == MAX_FIELD_CHARS
    assert len(state.validation_command) == MAX_FIELD_CHARS
    assert len(state.workdir) == MAX_FIELD_CHARS


def test_workdir_field_setter(tmp_path: Path) -> None:
    from cursor_goal.state import GoalState, _apply_field

    work = tmp_path / "project"
    work.mkdir()
    state = GoalState()
    _apply_field(state, "workdir", str(work))
    assert Path(state.workdir).resolve() == work.resolve()
    _apply_field(state, "workdir", None)
    assert state.workdir == ""
    with pytest.raises(ValueError, match="missing"):
        _apply_field(state, "workdir", str(tmp_path / "gone"))


def test_data_dir_is_insecure_none_with_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cursor_goal import path_trust as path_trust_mod
    from cursor_goal import state as state_mod

    monkeypatch.setenv("CURSOR_GOAL_DATA", str(tmp_path / "cfg"))
    monkeypatch.setattr(path_trust_mod, "path_has_symlink_or_reparse", lambda _p: True)
    assert state_mod.data_dir_is_insecure() is True
    msg = state_mod.refuse_if_data_dir_insecure()
    assert msg is not None
    assert "insecure" in msg


def test_data_dir_is_insecure_race_recheck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cursor_goal import path_trust as path_trust_mod
    from cursor_goal import state as state_mod

    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("CURSOR_GOAL_DATA", str(data))
    calls = {"n": 0}

    def flaky(_p: Path) -> bool:
        calls["n"] += 1
        return calls["n"] >= 2

    monkeypatch.setattr(path_trust_mod, "path_has_symlink_or_reparse", flaky)
    assert state_mod.data_dir_is_insecure() is True


def test_data_dir_is_insecure_windows_reparse_target(
    goal_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cursor_goal import path_trust as path_trust_mod
    from cursor_goal import state as state_mod

    monkeypatch.setattr(path_trust_mod.os, "name", "nt")
    monkeypatch.setattr(path_trust_mod, "path_has_symlink_or_reparse", lambda _p: False)
    monkeypatch.setattr(
        path_trust_mod, "_windows_path_is_reparse_point", lambda _p: True
    )
    assert state_mod.data_dir_is_insecure(goal_home) is True


def test_refuse_if_data_dir_insecure_nt_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cursor_goal import path_trust as path_trust_mod
    from cursor_goal import state as state_mod

    monkeypatch.setattr(path_trust_mod, "data_dir_is_insecure", lambda: True)
    monkeypatch.setattr(path_trust_mod.os, "name", "nt")
    monkeypatch.setenv("CURSOR_GOAL_DATA", str(tmp_path / "d"))
    msg = state_mod.refuse_if_data_dir_insecure()
    assert msg is not None
    assert "junction" in msg or "reparse" in msg


def test_refuse_if_data_dir_insecure_posix_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cursor_goal import path_trust as path_trust_mod
    from cursor_goal import state as state_mod

    monkeypatch.setattr(path_trust_mod, "data_dir_is_insecure", lambda: True)
    monkeypatch.setattr(path_trust_mod.os, "name", "posix")
    monkeypatch.setattr(
        path_trust_mod, "configured_data_dir_path", lambda: tmp_path / "d"
    )
    monkeypatch.setattr(
        path_trust_mod, "_absolute_without_resolve", lambda p: tmp_path / "d"
    )
    msg = state_mod.refuse_if_data_dir_insecure()
    assert msg is not None
    assert "chmod" in msg or "world-writable" in msg


def test_data_dir_is_insecure_mode_bits(
    goal_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cursor_goal import path_trust as path_trust_mod
    from cursor_goal import state as state_mod

    class FakeStat:
        st_mode = 0o777
        st_uid = 0

    monkeypatch.setattr(path_trust_mod.os, "name", "posix")
    monkeypatch.setattr(path_trust_mod.os, "getuid", lambda: 1, raising=False)
    monkeypatch.setattr(type(goal_home), "is_symlink", lambda self: False)
    monkeypatch.setattr(type(goal_home), "lstat", lambda self: FakeStat())
    # Not owned by uid 1 → insecure
    assert state_mod.data_dir_is_insecure(goal_home) is True

    FakeStat.st_uid = 1
    assert state_mod.data_dir_is_insecure(goal_home) is True  # still world-writable

    FakeStat.st_mode = 0o700
    assert state_mod.data_dir_is_insecure(goal_home) is False

    monkeypatch.setattr(type(goal_home), "is_symlink", lambda self: True)
    assert state_mod.data_dir_is_insecure(goal_home) is True

    monkeypatch.setattr(type(goal_home), "is_symlink", lambda self: False)
    monkeypatch.setattr(
        path_trust_mod, "_windows_path_is_reparse_point", lambda _p: False
    )
    monkeypatch.setattr(path_trust_mod.os, "name", "nt")
    assert state_mod.data_dir_is_insecure(goal_home) is False


def test_get_logger_invalid_level_and_log_file(
    goal_home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import logging

    from cursor_goal import logging_config as log_mod

    monkeypatch.setenv("CURSOR_GOAL_LOG", "NOTALEVEL")
    monkeypatch.setenv("CURSOR_GOAL_LOG_FILE", str(tmp_path / "cg.log"))
    log_mod._reset_for_tests()
    name = f"cursor_goal.test_log_{os.getpid()}"
    existing = logging.getLogger(name)
    existing.handlers.clear()
    logger = log_mod.get_logger(name)
    root = logging.getLogger("cursor_goal")
    assert root.level == logging.WARNING
    logger.warning("hello durable")
    log_path = tmp_path / "cg.log"
    assert log_path.is_file()
    assert "hello durable" in log_path.read_text(encoding="utf-8")

    # Default data-dir log path via CURSOR_GOAL_LOG_FILE=1
    log_mod._reset_for_tests()
    existing2 = logging.getLogger(name + "_b")
    existing2.handlers.clear()
    monkeypatch.setenv("CURSOR_GOAL_LOG_FILE", "1")
    monkeypatch.delenv("CURSOR_GOAL_LOG", raising=False)
    monkeypatch.setenv("CURSOR_GOAL_DATA", str(goal_home))
    logger_b = log_mod.get_logger(name + "_b")
    root_b = logging.getLogger("cursor_goal")
    assert root_b.level == logging.INFO
    logger_b.error("via data dir")
    assert (goal_home / "cursor-goal.log").is_file()


def test_get_logger_rejects_relative_log_file(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import logging

    from cursor_goal import logging_config as log_mod

    monkeypatch.setenv("CURSOR_GOAL_LOG_FILE", "relative/path.log")
    log_mod._reset_for_tests()
    name = f"cursor_goal.test_log_rel_{os.getpid()}"
    logging.getLogger(name).handlers.clear()
    log_mod.get_logger(name)
    err = capsys.readouterr().err
    assert "must be an absolute path" in err
    root = logging.getLogger("cursor_goal")
    assert not any(
        getattr(h, "stream", None) is log_mod._LOG_FILE_HANDLE for h in root.handlers
    )
    assert log_mod._LOG_FILE_HANDLE is None


def test_get_logger_refuses_insecure_data_dir_log(
    goal_home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import logging

    from cursor_goal import logging_config as log_mod
    from cursor_goal import path_trust as path_trust_mod

    monkeypatch.setenv("CURSOR_GOAL_LOG_FILE", "1")
    monkeypatch.setenv("CURSOR_GOAL_DATA", str(goal_home))
    monkeypatch.setattr(path_trust_mod, "data_dir_is_insecure", lambda: True)
    log_mod._reset_for_tests()
    name = f"cursor_goal.test_log_insec_{os.getpid()}"
    logging.getLogger(name).handlers.clear()
    log_mod.get_logger(name)
    err = capsys.readouterr().err
    assert "insecure" in err.lower()
    assert not (goal_home / "cursor-goal.log").is_file()
    log_mod._reset_for_tests()


def test_get_logger_refuses_symlink_custom_log_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import logging

    from cursor_goal import logging_config as log_mod
    from cursor_goal import path_trust as path_trust_mod

    target = tmp_path / "cg.log"
    monkeypatch.setenv("CURSOR_GOAL_LOG_FILE", str(target))
    monkeypatch.setattr(path_trust_mod, "path_has_symlink_or_reparse", lambda _p: True)
    log_mod._reset_for_tests()
    name = f"cursor_goal.test_log_sym_{os.getpid()}"
    logging.getLogger(name).handlers.clear()
    log_mod.get_logger(name)
    err = capsys.readouterr().err
    assert "symlink" in err.lower() or "reparse" in err.lower()
    log_mod._reset_for_tests()


def test_get_logger_log_file_oserror(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import logging

    from cursor_goal import logging_config as log_mod

    bad = tmp_path / "missing" / "nested" / "x.log"
    # Parent cannot be created if we point at a file-as-directory.
    blocker = tmp_path / "missing"
    blocker.write_text("not a dir", encoding="utf-8")
    monkeypatch.setenv("CURSOR_GOAL_LOG_FILE", str(bad))
    log_mod._reset_for_tests()
    name = f"cursor_goal.test_log_fail_{os.getpid()}"
    logging.getLogger(name).handlers.clear()
    log_mod.get_logger(name)
    root = logging.getLogger("cursor_goal")
    assert root.handlers  # stderr still attached


def test_default_log_path_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from cursor_goal import logging_config as log_mod

    monkeypatch.delenv("CURSOR_GOAL_DATA", raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    path = log_mod._default_log_path()
    assert path.name == "cursor-goal.log"
    assert str(home) in str(path) or "cursor-goal" in str(path)


def test_maybe_chmod_log_file_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from cursor_goal import logging_config as log_mod

    path = tmp_path / "x.log"
    path.write_text("x", encoding="utf-8")
    monkeypatch.setattr(log_mod.os, "name", "nt")
    log_mod._maybe_chmod_log_file(path)  # no-op on Windows name

    monkeypatch.setattr(log_mod.os, "name", "posix")

    def boom(_p: object, _m: int) -> None:
        raise OSError("denied")

    monkeypatch.setattr(log_mod.os, "chmod", boom)
    log_mod._maybe_chmod_log_file(path)  # swallows OSError

    called: list[int] = []

    def ok(_p: object, mode: int) -> None:
        called.append(mode)

    monkeypatch.setattr(log_mod.os, "chmod", ok)
    log_mod._maybe_chmod_log_file(path)
    assert called == [0o600]


def test_atomic_write_text_roundtrip(goal_home: Path) -> None:
    from cursor_goal.state import atomic_write_text

    path = goal_home / "atomic.txt"
    atomic_write_text(path, "payload\n")
    assert path.read_text(encoding="utf-8") == "payload\n"


def test_replace_private_temp_reraises_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cursor_goal.state import _replace_private_temp

    target = tmp_path / "goal.json"
    tmp = tmp_path / "goal.json.tmp"
    tmp.write_text("x", encoding="utf-8")

    def boom(_self: Path, _dest: Path) -> None:
        raise PermissionError("busy")

    monkeypatch.setattr(Path, "replace", boom)
    with pytest.raises(PermissionError, match="busy"):
        _replace_private_temp(tmp, target)


def test_atomic_write_cleans_tmp_on_failure(
    goal_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cursor_goal import state as state_mod

    path = goal_home / "atomic-fail.txt"
    real_replace = Path.replace

    def boom_replace(self: Path, target: Path) -> Path:
        if self.suffix == ".tmp" or str(self).endswith(".tmp"):
            raise OSError("replace failed")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", boom_replace)
    with pytest.raises(OSError):
        state_mod.atomic_write_text(path, "x")
    assert list(goal_home.glob("atomic-fail.txt.*.tmp")) == []


def test_atomic_write_posix_branch_and_unlink_oserror(
    goal_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cursor_goal import state as state_mod

    path = goal_home / "atomic-posix.txt"
    monkeypatch.setattr(state_mod.os, "name", "posix")
    state_mod.atomic_write_text(path, "posix-mode\n")
    assert path.read_text(encoding="utf-8") == "posix-mode\n"

    def boom_replace(self: Path, target: Path) -> Path:
        raise OSError("replace failed")

    def boom_unlink(self: Path, missing_ok: bool = False) -> None:
        raise OSError("busy")

    monkeypatch.setattr(Path, "replace", boom_replace)
    monkeypatch.setattr(Path, "unlink", boom_unlink)
    with pytest.raises(OSError):
        state_mod.atomic_write_text(goal_home / "atomic-posix2.txt", "y")


def test_stop_skips_last_response_when_insecure(
    goal_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cursor_goal.stop as stop_mod

    monkeypatch.setenv("CURSOR_GOAL_STOP_DRAIN_MS", "0")
    monkeypatch.setattr(
        stop_mod, "refuse_if_data_dir_insecure", lambda: "[goal] Error: insecure"
    )
    out = io.StringIO()
    from contextlib import redirect_stdout

    with redirect_stdout(out):
        stop_mod.emit({"followup_message": "x"})
    assert not (goal_home / "last-stop-response.json").is_file()


def test_scrubbed_env_adds_comspec_on_windows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from cursor_goal import validation as val_mod

    monkeypatch.setattr(val_mod.os, "name", "nt")
    system_root = tmp_path / "Windows"
    cmd = system_root / "System32" / "cmd.exe"
    cmd.parent.mkdir(parents=True)
    cmd.write_text("", encoding="utf-8")
    scrubbed = val_mod.scrubbed_validation_env(
        {
            "PATH": "C:\\Windows",
            "SystemRoot": str(system_root),
            "COMSPEC": "C:\\evil\\cmd.exe",
            "ComSpec": "C:\\evil\\cmd.exe",
        }
    )
    assert scrubbed.get("COMSPEC") == str(cmd)
    assert "ComSpec" not in scrubbed


def test_stop_redact_without_condition_marker() -> None:
    from cursor_goal.stop import _redact_followup_for_disk

    assert _redact_followup_for_disk("[GOAL] keep me") == "[GOAL] keep me"


def test_absolute_without_resolve_relative(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from cursor_goal import path_trust as path_trust_mod

    monkeypatch.chdir(tmp_path)
    out = path_trust_mod._absolute_without_resolve(Path("rel-data"))
    assert out.is_absolute()
    assert out.name == "rel-data"


def test_chmod_dir_private_oserror(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from cursor_goal import path_trust as path_trust_mod

    calls: list[tuple[object, int]] = []

    def boom(path: object, mode: int) -> None:
        calls.append((path, mode))
        raise OSError("denied")

    monkeypatch.setattr(path_trust_mod.os, "name", "posix")
    monkeypatch.setattr(path_trust_mod.os, "chmod", boom)
    with _captured_logs("cursor_goal.path_trust") as records:
        path_trust_mod._chmod_dir_private(tmp_path)
    assert calls == [(tmp_path, 0o700)]
    assert any("Could not chmod" in record.getMessage() for record in records)


def test_get_logger_existing_stream_and_child_handlers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import logging

    from cursor_goal import logging_config as log_mod

    log_mod._reset_for_tests()
    root = logging.getLogger("cursor_goal")
    existing = logging.StreamHandler()
    root.addHandler(existing)
    monkeypatch.delenv("CURSOR_GOAL_LOG_FILE", raising=False)
    # Reconfigure with StreamHandler already present (skip add branch).
    log_mod._CONFIGURED = False
    log_mod.get_logger("cursor_goal")
    child_name = f"cursor_goal.child_{os.getpid()}"
    child = logging.getLogger(child_name)
    child.addHandler(logging.StreamHandler())
    assert child.handlers
    log_mod.get_logger(child_name)
    assert child.handlers == []
    log_mod._reset_for_tests()


def test_windows_username_rejects_unsafe(monkeypatch: pytest.MonkeyPatch) -> None:
    from cursor_goal import win_acl

    monkeypatch.setattr(win_acl, "_windows_logon_name", lambda: None)
    monkeypatch.setattr(win_acl.sys, "platform", "linux")
    monkeypatch.setenv("USERNAME", "bad;user")
    monkeypatch.delenv("USER", raising=False)
    monkeypatch.setattr(win_acl.os, "getlogin", lambda: "")
    assert win_acl.windows_username() is None


def test_goal_lock_same_thread_reentrant(goal_home: Path) -> None:
    from cursor_goal.state import goal_lock

    marker = goal_home / "nested.txt"
    with goal_lock():
        with goal_lock():
            marker.write_text("ok", encoding="utf-8")
    assert marker.read_text(encoding="utf-8") == "ok"


def test_from_dict_rejects_invalid_block_fields(goal_home: Path) -> None:
    del goal_home
    with pytest.raises(ValueError, match="block_streak"):
        GoalState.from_dict(
            {
                "condition": "c",
                "turn_budget": 20,
                "turns_used": 0,
                "schema_version": 1,
                "status": "pursuing",
                "active": True,
                "block_streak": -1,
            }
        )
    with pytest.raises(ValueError, match="block_streak"):
        GoalState.from_dict(
            {
                "condition": "c",
                "turn_budget": 20,
                "turns_used": 0,
                "schema_version": 1,
                "status": "pursuing",
                "active": True,
                "block_streak": "nope",
            }
        )
    with pytest.raises(ValueError, match="condition_updated_pending"):
        GoalState.from_dict(
            {
                "condition": "c",
                "turn_budget": 20,
                "turns_used": 0,
                "schema_version": 1,
                "status": "pursuing",
                "active": True,
                "condition_updated_pending": "yes",
            }
        )
    with pytest.raises(ValueError, match="native_continuation"):
        GoalState.from_dict(
            {
                "condition": "c",
                "turn_budget": 20,
                "turns_used": 0,
                "schema_version": 1,
                "status": "pursuing",
                "active": True,
                "native_continuation": "yes",
            }
        )


def test_from_dict_accepts_native_continuation(goal_home: Path) -> None:
    del goal_home
    state = GoalState.from_dict(
        {
            "condition": "native",
            "turn_budget": 20,
            "turns_used": 0,
            "schema_version": 1,
            "status": "pursuing",
            "active": True,
            "native_continuation": True,
        }
    )
    assert state.native_continuation is True


def test_update_goal_fields_native_continuation(goal_home: Path) -> None:
    save_goal(GoalState(condition="c", created_at="t", status="pursuing", active=True))
    updated = update_goal_fields(native_continuation=True)
    assert updated is not None
    assert updated.native_continuation is True
    with pytest.raises(ValueError, match="native_continuation"):
        update_goal_fields(native_continuation="yes")


def test_native_continuation_env_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CURSOR_GOAL_NATIVE", raising=False)
    assert native_continuation_env_disabled() is False
    assert resolve_native_continuation_flag(True) is True
    assert resolve_native_continuation_flag(False) is False
    monkeypatch.setenv("CURSOR_GOAL_NATIVE", "0")
    assert native_continuation_env_disabled() is True
    assert resolve_native_continuation_flag(True) is False
    monkeypatch.setenv("CURSOR_GOAL_NATIVE", "off")
    assert native_continuation_env_disabled() is True
    monkeypatch.setenv("CURSOR_GOAL_NATIVE", "1")
    assert native_continuation_env_disabled() is False


def test_record_block_attempt_streak_and_same_turn(goal_home: Path) -> None:
    save_goal(GoalState(condition="c", created_at="t", status="pursuing", active=True))
    state, status = record_block_attempt("Missing API key")
    assert status == "recorded"
    assert state is not None
    assert state.block_streak == 1
    assert state.status == "pursuing"
    # Same turn / same reason does not increment.
    state2, status2 = record_block_attempt("missing api key")
    assert status2 == "recorded"
    assert state2 is not None
    assert state2.block_streak == 1
    update_goal_fields(turns_used=1)
    state3, status3 = record_block_attempt("MISSING API KEY")
    assert status3 == "recorded"
    assert state3 is not None
    assert state3.block_streak == 2
    update_goal_fields(turns_used=2)
    state4, status4 = record_block_attempt("missing api key")
    assert status4 == "blocked"
    assert state4 is not None
    assert state4.status == "blocked"
    assert state4.active is False
    assert state4.block_streak == 3


def test_record_block_attempt_different_reason_resets(goal_home: Path) -> None:
    save_goal(GoalState(condition="c", created_at="t", status="pursuing", active=True))
    record_block_attempt("missing secret")
    update_goal_fields(turns_used=1)
    state, status = record_block_attempt("permission denied")
    assert status == "recorded"
    assert state is not None
    assert state.block_streak == 1
    assert state.last_block_reason == "permission denied"


def test_record_block_attempt_empty_and_not_pursuing(goal_home: Path) -> None:
    assert record_block_attempt("waiting")[1] == "missing"
    assert record_block_attempt("   ")[1] == "empty_reason"
    save_goal(GoalState(condition="c", created_at="t", status="paused", active=False))
    _state, status = record_block_attempt("waiting")
    assert status == "not_pursuing"
    assert record_block_attempt("waiting")[0] is not None


def test_update_goal_condition_invalidates_signals(goal_home: Path) -> None:
    assert update_goal_condition("x")[1] == "missing"
    save_goal(
        GoalState(
            condition="old outcome",
            created_at="same-id",
            status="pursuing",
            active=True,
        )
    )
    record_parse_result("YES", "looks done")
    record_parse_audit("CLEAR", "nothing remains")
    assert has_eval_signal()
    assert has_audit_signal()
    state, status = update_goal_condition("new broader outcome")
    assert status == "ok"
    assert state is not None
    assert state.condition == "new broader outcome"
    assert state.created_at == "same-id"
    assert state.condition_updated_pending is True
    assert not has_eval_signal()
    assert not has_audit_signal()
    assert take_condition_updated_pending() is True
    assert take_condition_updated_pending() is False
    _, unchanged = update_goal_condition("new broader outcome")
    assert unchanged == "unchanged"
    _, empty = update_goal_condition("  ")
    assert empty == "empty"
    save_goal(
        GoalState(
            condition="done-cond",
            created_at="t",
            status="achieved",
            active=False,
        )
    )
    _, refused = update_goal_condition("another")
    assert refused == "not_updatable"


def test_from_dict_accepts_blocked_and_pending(goal_home: Path) -> None:
    del goal_home
    state = GoalState.from_dict(
        {
            "condition": "c",
            "turn_budget": 20,
            "turns_used": 1,
            "schema_version": 1,
            "status": "blocked",
            "active": False,
            "block_streak": 3,
            "last_block_reason": "missing key",
            "last_block_turn_key": "1:0",
            "condition_updated_pending": True,
        }
    )
    assert state.status == "blocked"
    assert state.block_streak == 3
    assert state.last_block_reason == "missing key"
    assert state.condition_updated_pending is True


def test_take_condition_updated_pending_no_goal_and_errors(
    goal_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cursor_goal import state as state_mod

    assert take_condition_updated_pending() is False

    def boom(_mutator: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(state_mod, "mutate_goal", boom)
    assert take_condition_updated_pending() is False
