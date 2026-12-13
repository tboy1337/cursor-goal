#!/usr/bin/env bash
# uninstall-goal.sh — Remove /cursor-goal install artifacts from Cursor user config

set -euo pipefail
CDPATH=''

INSTALL_DIR="${HOME}/.cursor/skills/cursor-goal"
LEGACY_INSTALL_DIR="${HOME}/.cursor/skills/goal"
AGENTS_DIR="${HOME}/.cursor/agents"
DATA_DIR="${HOME}/.cursor-goal/data"
CURSOR_HOOKS_FILE="${HOME}/.cursor/hooks.json"
REMOVE_DATA="${1:-}"
HOOKS_CLEAN_OK=1
AGENT_PROVENANCE_MARKER="cursor-goal:managed-agent"

# Only remove agent files this project actually installed — never blow away
# a hand-authored file with the same name that the user deliberately created
# or edited (no provenance marker == not ours to delete).
is_goal_managed_agent_file() {
  [ -f "$1" ] && grep -Eq -- "$AGENT_PROVENANCE_MARKER" "$1" 2>/dev/null
}

detect_python() {
  local cand abs
  for cand in python3 python; do
    if command -v "$cand" >/dev/null 2>&1; then
      if "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
        abs="$("$cand" -c 'import sys; print(sys.executable)' 2>/dev/null || true)"
        if [ -n "$abs" ]; then
          echo "$abs"
          return 0
        fi
      fi
    fi
  done
  return 1
}

PKG_ROOT=""
if [ -d "${INSTALL_DIR}/cursor_goal" ]; then
  PKG_ROOT="$INSTALL_DIR"
elif [ -d "${LEGACY_INSTALL_DIR}/cursor_goal" ]; then
  PKG_ROOT="$LEGACY_INSTALL_DIR"
fi

if [ -f "$CURSOR_HOOKS_FILE" ]; then
  HOOKS_CLEAN_OK=0
  if PY="$(detect_python)"; then
    if [ -n "$PKG_ROOT" ]; then
      if "$PY" - "$PKG_ROOT" "$CURSOR_HOOKS_FILE" <<'PY'
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from cursor_goal.hooks_config import remove_hooks_at_path

remove_hooks_at_path(Path(sys.argv[2]))
print("hooks cleaned")
PY
      then
        HOOKS_CLEAN_OK=1
      fi
    else
      if "$PY" - "$CURSOR_HOOKS_FILE" <<'PY'
import json
import os
import secrets
import sys
from pathlib import Path

path = Path(sys.argv[1])
data = json.loads(path.read_text(encoding="utf-8-sig"))
hooks = data.get("hooks") or {}

def is_goal_hook(item: object, marker: str) -> bool:
    if not isinstance(item, dict):
        return False
    return item.get("_cursor_goal") == marker

for event, marker in (
    ("stop", "cursor_goal_stop_hook"),
    ("subagentStop", "cursor_goal_subagent_stop_hook"),
    ("subagentStop", "cursor_goal_subagent_audit_stop_hook"),
):
    entries = hooks.get(event) or []
    hooks[event] = [item for item in entries if not is_goal_hook(item, marker)]
data["hooks"] = hooks
tmp = path.with_name(f"{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
payload = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
fd = os.open(tmp, flags, 0o600)
with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
    handle.write(payload)
tmp.replace(path)
print("hooks cleaned")
PY
      then
        HOOKS_CLEAN_OK=1
      fi
    fi
  fi
  if [ "$HOOKS_CLEAN_OK" -eq 1 ]; then
    echo "[uninstall-goal] Removed stop hook entries from hooks.json"
  else
    echo "[uninstall-goal] ACTION REQUIRED: could not clean stop hooks from:"
    echo "  $CURSOR_HOOKS_FILE"
    echo "  Leaving skill tree in place so hooks do not point at deleted files."
    echo "  Remove cursor-goal stop hook entries manually, then re-run uninstall."
    exit 1
  fi
fi

# Best-effort wake disarm before deleting the skill tree.
RUN_GOAL=""
if [ -f "${INSTALL_DIR}/scripts/run_goal.py" ]; then
  RUN_GOAL="${INSTALL_DIR}/scripts/run_goal.py"
elif [ -f "${LEGACY_INSTALL_DIR}/scripts/run_goal.py" ]; then
  RUN_GOAL="${LEGACY_INSTALL_DIR}/scripts/run_goal.py"
fi
if [ -n "$RUN_GOAL" ]; then
  if PY="$(detect_python)"; then
    if "$PY" -u "$RUN_GOAL" wake disarm >/dev/null 2>&1; then
      echo "[uninstall-goal] Disarmed wake watchdog"
    else
      echo "[uninstall-goal] Warning: wake disarm failed (continuing uninstall)"
    fi
  fi
fi

echo "[uninstall-goal] Removing skill at $INSTALL_DIR"
rm -rf "$INSTALL_DIR"
if [ -d "$LEGACY_INSTALL_DIR" ]; then
  echo "[uninstall-goal] Removing legacy skill at $LEGACY_INSTALL_DIR"
  rm -rf "$LEGACY_INSTALL_DIR"
fi

# Clean installer backup debris (in-root bak folders + ~/.cursor-goal/backups).
shopt -s nullglob
for bak in "${HOME}/.cursor/skills"/goal.bak.* "${HOME}/.cursor/skills"/cursor-goal.bak.*; do
  rm -rf "$bak"
  echo "[uninstall-goal] Removed backup $bak"
done
rm -rf "${HOME}/.cursor-goal/backups"
echo "[uninstall-goal] Removed ~/.cursor-goal/backups"
for bak in "${AGENTS_DIR}"/goalKeeper.md.bak.* "${AGENTS_DIR}"/goal-evaluator.md.bak.* "${AGENTS_DIR}"/goal-auditor.md.bak.*; do
  rm -f "$bak"
done
for bak in "${CURSOR_HOOKS_FILE}".bak.*; do
  rm -f "$bak"
  echo "[uninstall-goal] Removed backup $bak"
done
shopt -u nullglob

echo "[uninstall-goal] Removing agent definitions"
for agent in "${AGENTS_DIR}/goalKeeper.md" "${AGENTS_DIR}/goal-evaluator.md" "${AGENTS_DIR}/goal-auditor.md"; do
  if [ -f "$agent" ]; then
    if is_goal_managed_agent_file "$agent"; then
      rm -f "$agent"
      echo "[uninstall-goal] Removed $agent"
    else
      echo "[uninstall-goal] Left $agent in place (missing cursor-goal provenance marker; looks hand-edited or foreign)"
    fi
  fi
done

if [ "$REMOVE_DATA" = "--purge-data" ]; then
  rm -rf "${HOME}/.cursor-goal"
  echo "[uninstall-goal] Purged $HOME/.cursor-goal"
else
  echo "[uninstall-goal] Left data at $DATA_DIR (pass --purge-data to remove)"
fi

echo "[uninstall-goal] Done."
