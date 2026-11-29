#!/usr/bin/env python3
# pylint: disable=invalid-name
"""Non-IDE wake smoke: create → arm → child wake loop → disarm.

Spawns ``run_goal.py wake loop`` as a real subprocess (not a thread in this
process) so PID ownership and ``disarm(kill_loop=True)`` are exercised.
Does not require Cursor. Exit 0 on success. IDE E2E remains manual
(see docs/release.md).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path


def _smoke_temp_base() -> str | None:
    """Prefer a non-symlink temp root (macOS /var/folders → /private/...)."""
    override = (os.environ.get("CURSOR_GOAL_SMOKE_BASE") or "").strip()
    if override:
        return override
    try:
        path = Path(tempfile.gettempdir()).resolve()
    except OSError:
        return None
    if path.is_dir() and not path.is_symlink():
        return str(path)
    return None


def _prepare_smoke_env(root: Path) -> None:
    """Point imports at src/ and enable a short, permissive wake loop."""
    src = root / "src"
    prior = os.environ.get("PYTHONPATH", "")
    os.environ["PYTHONPATH"] = str(src) if not prior else f"{src}{os.pathsep}{prior}"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    os.environ["CURSOR_GOAL_WAKE"] = "1"
    os.environ["CURSOR_GOAL_WAKE_INTERVAL_S"] = "5"
    os.environ["CURSOR_GOAL_ALLOW_DEAD_WAKE"] = "1"
    os.environ["CURSOR_GOAL_SKIP_ACL"] = "1"
    os.environ["CURSOR_GOAL_ALLOW_ANY_WORKDIR"] = "1"


def _smoke_data_dir(tmp: str) -> Path:
    """Create the smoke data directory and prefer its real path."""
    data = Path(tmp) / "data"
    data.mkdir()
    # Prefer realpath so macOS /var → /private/var ancestors are resolved.
    try:
        return data.resolve()
    except OSError:
        return data


def _smoke_cli_invoke(cli_main: Callable[[list[str]], int], *args: str) -> int:
    """Run one cursor-goal CLI command inside the smoke process."""
    return int(cli_main(list(args)))


def _smoke_step_failed(
    cli_main: Callable[[list[str]], int], args: tuple[str, ...], message: str
) -> bool:
    """Return True and print *message* when the CLI step exits non-zero."""
    if _smoke_cli_invoke(cli_main, *args) == 0:
        return False
    print(message, file=sys.stderr)
    return True


def _run_goal_script(root: Path) -> Path:
    """Repo skill entry point used to spawn the wake loop child."""
    return root / ".cursor" / "skills" / "cursor-goal" / "scripts" / "run_goal.py"


def _spawn_wake_loop(script: Path, stderr_path: Path) -> subprocess.Popen[bytes]:
    """Start ``run_goal.py wake loop`` as its own process."""
    stderr_file = stderr_path.open("wb")
    try:
        return subprocess.Popen(  # nosec B603
            [sys.executable, "-u", str(script), "wake", "loop", "--interval", "5"],
            stdout=subprocess.DEVNULL,
            stderr=stderr_file,
            env=os.environ.copy(),
        )
    finally:
        stderr_file.close()


def _loop_stderr(stderr_path: Path) -> str:
    try:
        return stderr_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _wait_until_ready(
    status_report: Callable[[], dict[str, object]],
    proc: subprocess.Popen[bytes],
    stderr_path: Path,
) -> int:
    """Wait until the child is alive, owned, and continuation-ready."""
    deadline = time.monotonic() + 20
    report: dict[str, object] = {}
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            print(_loop_stderr(stderr_path), file=sys.stderr)
            print(
                f"wake smoke: loop exited early code={proc.returncode}",
                file=sys.stderr,
            )
            return 1
        report = status_report()
        if (
            report.get("pid_alive") is True
            and report.get("pid_owned") is True
            and report.get("continuation_ready") is True
        ):
            return 0
        time.sleep(0.25)
    print(json.dumps(report, indent=2), file=sys.stderr)
    print(_loop_stderr(stderr_path), file=sys.stderr)
    print(
        "wake smoke: pid_alive, pid_owned, and continuation_ready were not all true",
        file=sys.stderr,
    )
    return 1


def _stop_child(
    disarm: Callable[..., object],
    proc: subprocess.Popen[bytes],
    status_report: Callable[[], dict[str, object]],
    stderr_path: Path,
) -> int:
    """disarm(kill_loop=True) must stop the child and clear pid_alive."""
    try:
        disarm(kill_loop=True)
    except Exception as exc:  # noqa: BLE001 — smoke must report cleanup failure
        print(f"wake smoke: disarm failed: {exc}", file=sys.stderr)
        proc.kill()
        proc.wait(timeout=5)
        return 1
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
        print(_loop_stderr(stderr_path), file=sys.stderr)
        print("wake smoke: child still alive after disarm", file=sys.stderr)
        return 1
    report = status_report()
    if report.get("pid_alive") is True:
        print(json.dumps(report, indent=2), file=sys.stderr)
        print("wake smoke: pid_alive still true after disarm", file=sys.stderr)
        return 1
    return 0


def _run_smoke(root: Path, tmp: str) -> int:
    """Create, arm, and confirm a child wake loop. Imports follow sys.path setup."""
    # Deferred: _prepare_smoke_env inserts src/ on sys.path first so this
    # script runs without an editable install.
    from cursor_goal.cli import (  # isort: skip  # pylint: disable=import-outside-toplevel
        main as cli_main,
    )
    from cursor_goal.wake import (  # isort: skip  # pylint: disable=import-outside-toplevel
        disarm,
        status_report,
    )

    script = _run_goal_script(root)
    if not script.is_file():
        print(f"wake smoke: missing {script}", file=sys.stderr)
        return 1
    if _smoke_step_failed(
        cli_main,
        ("manage", "create", "wake smoke goal", "--budget", "5"),
        "wake smoke: manage create failed",
    ):
        return 1
    # create already arms when wake is enabled; ensure armed.
    if _smoke_step_failed(
        cli_main,
        ("wake", "arm", "--interval", "5"),
        "wake smoke: wake arm failed",
    ):
        return 1
    stderr_path = Path(tmp) / "wake-loop-stderr.txt"
    proc = _spawn_wake_loop(script, stderr_path)
    ready = 1
    try:
        ready = _wait_until_ready(status_report, proc, stderr_path)
    finally:
        stop_code = _stop_child(disarm, proc, status_report, stderr_path)
    if ready != 0:
        return ready
    if stop_code != 0:
        return stop_code
    print("wake-smoke: ok")
    return 0


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    _prepare_smoke_env(root)
    with tempfile.TemporaryDirectory(
        prefix="cursor-goal-wake-smoke-",
        ignore_cleanup_errors=True,
        dir=_smoke_temp_base(),
    ) as tmp:
        os.environ["CURSOR_GOAL_DATA"] = str(_smoke_data_dir(tmp))
        return _run_smoke(root, tmp)


if __name__ == "__main__":
    raise SystemExit(main())
