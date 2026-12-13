#!/usr/bin/env bash
# Run ShellCheck on repository bash scripts.
# Usage: ./scripts/run-shellcheck.sh
# Compatible with Bash 3.2+ (macOS system bash).
#
# Discovery matches scripts/verify.py bash_scripts(): top-level scripts/*.{sh,bash}
# plus the skill and plugin wake_loop.sh entry points, sorted.

set -euo pipefail
CDPATH=''

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

if ! command -v shellcheck >/dev/null 2>&1; then
  echo "[shellcheck] shellcheck not found on PATH." >&2
  echo "[shellcheck] Install via: pip install shellcheck-py" >&2
  echo "[shellcheck] Or: https://github.com/koalaman/shellcheck#installing" >&2
  exit 2
fi

collect_scripts() {
  local path
  # No nullglob: Bash 3.2 (macOS) still leaves an unmatched glob as a literal,
  # and [ -f ] drops it. This stays aligned with verify.py's non-recursive glob.
  for path in "${REPO_ROOT}/scripts/"*.sh "${REPO_ROOT}/scripts/"*.bash; do
    if [ -f "$path" ]; then
      printf '%s\n' "$path"
    fi
  done
  local wake plugin
  wake="${REPO_ROOT}/.cursor/skills/cursor-goal/scripts/wake_loop.sh"
  plugin="${REPO_ROOT}/plugins/cursor-goal/skills/cursor-goal/scripts/wake_loop.sh"
  if [ -f "$wake" ]; then
    printf '%s\n' "$wake"
  fi
  if [ -f "$plugin" ]; then
    printf '%s\n' "$plugin"
  fi
}

SCRIPTS=()
while IFS= read -r line; do
  [ -n "$line" ] && SCRIPTS+=("$line")
done <<EOF
$(collect_scripts | sort)
EOF

if [ "${#SCRIPTS[@]}" -eq 0 ]; then
  echo "[shellcheck] No bash scripts found under scripts/" >&2
  exit 1
fi

echo "[shellcheck] Checking ${#SCRIPTS[@]} script(s)..."
shellcheck --severity=warning "${SCRIPTS[@]}"
echo "[shellcheck] All scripts passed"
