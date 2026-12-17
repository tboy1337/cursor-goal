#!/usr/bin/env python3
"""Publish the current package version to GitHub when CI did not.

Three probes (GitHub release, remote tag, local tag) are taken twice.
``publication_plan`` skips only when the release and the remote tag both
exist, so a cancelled CI run cannot leave ``vX.Y.Z`` unpublished.

Usage (repo root):
  py -3 scripts/publish_release.py
  py -3 scripts/publish_release.py --plan-only
  py -3 scripts/publish_release.py --build-only
  py -3 scripts/publish_release.py --dist-ready
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import subprocess
import sys
from pathlib import Path

from check_version_sync import (
    PLAN_ABORT,
    PLAN_PUBLISH,
    PLAN_REPAIR_TAG,
    PLAN_SKIP,
    PROBE_ERROR,
    classify_gh_release,
    classify_local_tag,
    classify_ls_remote,
    parse_pyproject_version_text,
    publication_plan,
)

LOG = logging.getLogger("publish_release")
_PROBE_ATTEMPTS = 2
_COMMAND_TIMEOUT_SEC = 120


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _run(cmd: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run a fixed argv list. Callers pass git, gh, or python, never a shell."""
    LOG.info("run %s", cmd)
    # Argv is built in this file (git, gh, python -m build), not user input.
    return subprocess.run(  # nosec B603
        cmd,
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
        timeout=_COMMAND_TIMEOUT_SEC,
    )


def _probe_once(root: Path, tag: str) -> tuple[str, str, str]:
    local = _run(["git", "rev-parse", "--verify", f"refs/tags/{tag}"], cwd=root)
    remote = _run(
        ["git", "ls-remote", "--tags", "origin", f"refs/tags/{tag}"],
        cwd=root,
    )
    release = _run(["gh", "release", "view", tag], cwd=root)
    return (
        classify_gh_release(
            returncode=release.returncode,
            stdout=release.stdout,
            stderr=release.stderr,
        ),
        classify_ls_remote(returncode=remote.returncode, stdout=remote.stdout),
        classify_local_tag(returncode=local.returncode),
    )


def probe_release(root: Path, tag: str) -> tuple[str, str, str]:
    """Probe up to ``_PROBE_ATTEMPTS`` times. A later attempt replaces an error."""
    github, remote, local = _probe_once(root, tag)
    attempt = 1
    while PROBE_ERROR in {github, remote, local} and attempt < _PROBE_ATTEMPTS:
        LOG.info("retrying release probes for %s after an error", tag)
        again_github, again_remote, again_local = _probe_once(root, tag)
        github = again_github if github == PROBE_ERROR else github
        remote = again_remote if remote == PROBE_ERROR else remote
        local = again_local if local == PROBE_ERROR else local
        attempt += 1
    return github, remote, local


def _release_notes(tag: str) -> str:
    return "\n".join(
        [
            f"## cursor-goal {tag}",
            "",
            "### Install for Cursor (required)",
            f"1. Download the **source** archive or clone `--branch {tag}`",
            "2. Run `./scripts/install-goal.sh` or `scripts/install-goal.ps1`",
            "3. Or import this **git repository / tag** in Cursor Dashboard → "
            "Plugins (Teams marketplace) — there is no separate plugin zip artifact",
            "",
            "The attached `.whl` / sdist are for **development** (`pip install`) "
            "only — they do **not** register the Cursor skill, agents, or stop hook.",
            "",
            "See [docs/install.md]"
            f"(https://github.com/tboy1337/cursor-goal/blob/{tag}/docs/install.md).",
            "",
        ]
    )


def _build_dist(root: Path) -> list[Path]:
    dist = root / "dist"
    dist.mkdir(exist_ok=True)
    for child in dist.iterdir():
        if child.is_file():
            child.unlink()
    built = _run([sys.executable, "-m", "build"], cwd=root)
    if built.returncode != 0:
        LOG.error("build failed: %s", built.stderr.strip())
        raise RuntimeError("python -m build failed")
    artifacts = sorted(
        path
        for path in dist.iterdir()
        if path.is_file() and path.name != "SHA256SUMS.txt"
    )
    if not artifacts:
        raise RuntimeError(f"no build artifacts in {dist}")
    sums = dist / "SHA256SUMS.txt"
    lines = [
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}"
        for path in artifacts
    ]
    sums.write_text("\n".join(lines) + "\n", encoding="utf-8")
    LOG.info("wrote %s for %s artifact(s)", sums, len(artifacts))
    return [*artifacts, sums]


def _dist_files(root: Path) -> list[Path]:
    dist = root / "dist"
    if not dist.is_dir():
        raise RuntimeError(f"missing dist directory: {dist}")
    artifacts = sorted(path for path in dist.iterdir() if path.is_file())
    packages = [
        path
        for path in artifacts
        if path.suffix == ".whl" or path.name.endswith(".tar.gz")
    ]
    if not packages:
        raise RuntimeError(f"no wheel or sdist in {dist}")
    LOG.info("using %s existing dist file(s)", len(artifacts))
    return artifacts


def _create_release(root: Path, tag: str, target: str, artifacts: list[Path]) -> None:
    cmd = [
        "gh",
        "release",
        "create",
        tag,
        "--target",
        target,
        "--title",
        f"cursor-goal {tag}",
        "--notes",
        _release_notes(tag),
        *[str(path) for path in artifacts],
    ]
    created = _run(cmd, cwd=root)
    if created.returncode != 0:
        LOG.error("gh release create failed: %s", created.stderr.strip())
        raise RuntimeError(f"gh release create {tag} failed")
    LOG.info("created GitHub release %s at %s", tag, target)


def _publish(root: Path, tag: str, target: str) -> None:
    _create_release(root, tag, target, _build_dist(root))


def _repair_tag(root: Path, tag: str) -> None:
    local = _run(["git", "rev-parse", "--verify", f"refs/tags/{tag}"], cwd=root)
    if local.returncode != 0:
        raise RuntimeError(
            f"release {tag} exists but local tag is missing; cannot push it"
        )
    pushed = _run(["git", "push", "origin", f"refs/tags/{tag}"], cwd=root)
    if pushed.returncode != 0:
        LOG.error("git push tag failed: %s", pushed.stderr.strip())
        raise RuntimeError(f"failed to push tag {tag}")
    LOG.info("pushed existing tag %s", tag)


def _head_sha(root: Path) -> str:
    head = _run(["git", "rev-parse", "HEAD"], cwd=root)
    if head.returncode != 0:
        raise RuntimeError(head.stderr.strip() or "git rev-parse HEAD failed")
    return head.stdout.strip()


def _ensure_version_sync(root: Path) -> None:
    checked = _run(
        [sys.executable, str(root / "scripts" / "check_version_sync.py")], cwd=root
    )
    if checked.returncode != 0:
        LOG.error(
            "version sync failed: %s", checked.stderr.strip() or checked.stdout.strip()
        )
        raise RuntimeError("version pins are not in sync")
    LOG.info("%s", checked.stdout.strip())


def _apply_plan(root: Path, tag: str, plan: str, mode: str) -> bool:
    """Carry out *plan*. Return True when the release should be re-probed."""
    if plan == PLAN_REPAIR_TAG:
        _repair_tag(root, tag)
        return True
    if plan != PLAN_PUBLISH:
        raise RuntimeError(f"unknown publication plan {plan}")
    if mode == "build-only":
        _build_dist(root)
        LOG.info(
            "build-only wrote dist for %s; release is created by --dist-ready", tag
        )
        return False
    if mode == "dist-ready":
        _create_release(root, tag, _head_sha(root), _dist_files(root))
        return True
    _publish(root, tag, _head_sha(root))
    return True


def publish_current_version(root: Path, *, mode: str) -> int:
    """Publish ``pyproject.toml``'s version when the redundant probes allow it.

    *mode* is ``full``, ``plan-only``, ``dry-run``, ``build-only``, or ``dist-ready``.
    CI builds with ``build-only``, attests the artifacts, then uploads them with
    ``dist-ready``.
    """
    _ensure_version_sync(root)
    version = parse_pyproject_version_text(
        (root / "pyproject.toml").read_text(encoding="utf-8")
    )
    tag = f"v{version}"
    github, remote, local = probe_release(root, tag)
    plan = publication_plan(github_release=github, remote_tag=remote, local_tag=local)
    LOG.info("publication plan=%s tag=%s mode=%s", plan, tag, mode)
    if mode == "plan-only":
        print(plan)
        return 1 if plan == PLAN_ABORT else 0
    if plan == PLAN_ABORT:
        LOG.error("refusing to publish %s without two successful remote probes", tag)
        return 1
    if plan == PLAN_SKIP:
        LOG.info("%s is already published", tag)
        return 0
    if mode == "dry-run":
        LOG.info("dry-run would %s %s", plan, tag)
        return 0
    if not _apply_plan(root, tag, plan, mode):
        return 0
    confirmed_github, confirmed_remote, confirmed_local = probe_release(root, tag)
    confirmed = publication_plan(
        github_release=confirmed_github,
        remote_tag=confirmed_remote,
        local_tag=confirmed_local,
    )
    if confirmed != PLAN_SKIP:
        LOG.error("post-publish probes are not skip: %s", confirmed)
        return 1
    LOG.info("confirmed %s release and remote tag", tag)
    return 0


def _mode_from_args(args: argparse.Namespace) -> str:
    selected = [
        name
        for name, enabled in (
            ("plan-only", args.plan_only),
            ("dry-run", args.dry_run),
            ("build-only", args.build_only),
            ("dist-ready", args.dist_ready),
        )
        if enabled
    ]
    if len(selected) > 1:
        raise ValueError(f"choose one publish mode, got {selected}")
    if not selected:
        return "full"
    return selected[0]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--plan-only",
        action="store_true",
        help="Print skip, publish, repair-tag, or abort. Exit 1 on abort.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Probe and log the plan without creating a release",
    )
    parser.add_argument(
        "--build-only",
        action="store_true",
        help="Write dist artifacts when a release is needed; do not upload",
    )
    parser.add_argument(
        "--dist-ready",
        action="store_true",
        help="Upload the existing dist directory after attestation",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        return publish_current_version(_repo_root(), mode=_mode_from_args(args))
    except (OSError, RuntimeError, subprocess.TimeoutExpired, ValueError) as exc:
        LOG.error("%s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
